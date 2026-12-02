"""A real headless browser for the pages, driven with the standard library only.

No browser library is a dependency: the test finds a Chrome or Chromium binary already on
``PATH`` and speaks the DevTools protocol to it over a pipe (``--remote-debugging-pipe``: JSON
messages ended by NUL on the child's file descriptors 3 and 4), so no DevTools port is opened.
Without a binary the tests that need one are skipped and say so.

The browser cannot reach a Unix socket, so :class:`PageProxy` stands in for the private
network's HTTPS proxy: it listens on a loopback port the OS chooses, speaks TLS with a
certificate made for :data:`tests.web_support.PAGE` (the browser trusts it by its key hash
only), removes any identity header the browser sent, adds ``Tailscale-User-Login`` for the
person the test names, and passes the bytes to the web program's socket. The browser resolves
the page's name to that port (``--host-resolver-rules``), so it sends the real ``Host`` and
``Origin`` the web program checks. The proxy counts the requests it passed, by path, and the
event streams open now, so a test counts streams where the server sees them.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import select
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tests.web_support import PAGE

BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
EVENTS_PATH = "/api/events"
IDENTITY_HEADERS = (b"tailscale-user-login", b"tailscale-user-name", b"tailscale-user-profile-pic")


def browser_binary() -> str | None:
    for name in BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return None


# -- the proxy ------------------------------------------------------------------------


def _certificate(directory: Path) -> tuple[Path, Path, str]:
    """A self-signed certificate for the page's name; its files and its key's SPKI hash."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, PAGE)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(PAGE)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "page.crt", directory / "page.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    spki = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return cert_path, key_path, base64.b64encode(hashlib.sha256(spki).digest()).decode()


def _rewrite_head(head: bytes, login: str) -> tuple[bytes, str]:
    """The request head with the browser's identity headers replaced by the proxy's own."""
    lines = head.split(b"\r\n")
    kept = [
        line
        for line in lines[1:]
        if line and line.split(b":", 1)[0].strip().lower() not in IDENTITY_HEADERS
    ]
    target = lines[0].split(b" ")[1].decode("latin-1") if b" " in lines[0] else ""
    out = [lines[0], *kept, b"Tailscale-User-Login: " + login.encode()]
    return b"\r\n".join(out) + b"\r\n\r\n", target.split("?", 1)[0]


class PageProxy:
    """HTTPS on 127.0.0.1 (a port the OS picks) to the web program's Unix socket."""

    def __init__(self, web_socket: Path, login: str, directory: Path):
        self.web_socket, self.login = web_socket, login
        cert, key, self.spki = _certificate(directory)
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._tls.load_cert_chain(cert, key)
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.paths: Counter[str] = Counter()
        self.open_streams = 0
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        #: While cleared, a new event stream waits in the proxy before reaching the program.
        self.streams_pass = threading.Event()
        self.streams_pass.set()
        self._closed = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                raw, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(raw,), daemon=True).start()

    def _serve(self, raw: socket.socket) -> None:
        try:
            near = self._tls.wrap_socket(raw, server_side=True)
        except (OSError, ssl.SSLError):
            raw.close()
            return
        try:
            self._forward(near)
        except (OSError, ssl.SSLError):
            pass
        finally:
            near.close()

    def _forward(self, near: ssl.SSLSocket) -> None:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = near.recv(65536)
            if not chunk:
                return
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        new_head, path = _rewrite_head(head + b"\r\n\r\n", self.login)
        stream = path == EVENTS_PATH
        with self._changed:
            self.paths[path] += 1  # counted when it arrives, held or not
            self._changed.notify_all()
        if stream:
            self.streams_pass.wait(30)
            with self._changed:
                self.open_streams += 1
                self._changed.notify_all()
        far = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            far.connect(str(self.web_socket))
            far.sendall(new_head + rest)
            self._pump(near, far)
        finally:
            far.close()
            if stream:
                with self._changed:
                    self.open_streams -= 1
                    self._changed.notify_all()

    @staticmethod
    def _pump(near: ssl.SSLSocket, far: socket.socket) -> None:
        """Bytes both ways until the web program closes (it closes after every response)."""
        while True:
            ready, _, _ = select.select([near, far], [], [], 60)
            if not ready:
                return
            if far in ready:
                data = far.recv(65536)
                if not data:
                    return
                near.sendall(data)
            if near in ready:
                data = near.recv(65536)
                if not data:
                    return
                far.sendall(data)

    def wait_streams(self, count: int, timeout: float = 15.0) -> int:
        """Wait until exactly ``count`` event streams are open; the number open then."""
        deadline = time.monotonic() + timeout
        with self._changed:
            while self.open_streams != count:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
            return self.open_streams

    def wait_requests(self, path: str, count: int, timeout: float = 15.0) -> int:
        """Wait until ``path`` was asked for at least ``count`` times; how many times."""
        deadline = time.monotonic() + timeout
        with self._changed:
            while self.paths[path] < count:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
            return self.paths[path]

    def close(self) -> None:
        self.streams_pass.set()
        self._listener.close()


# -- the browser ----------------------------------------------------------------------


class BrowserError(Exception):
    pass


class Browser:
    """Headless Chrome on a DevTools pipe, with one page target attached."""

    def __init__(self, binary: str, proxy: PageProxy, profile: Path):
        to_child_r, self._to_child = os.pipe()
        self._from_child, from_child_w = os.pipe()
        args = [
            binary,
            "--headless=new",
            "--remote-debugging-pipe",
            f"--user-data-dir={profile}",
            f"--host-resolver-rules=MAP {PAGE} 127.0.0.1:{proxy.port}",
            f"--ignore-certificate-errors-spki-list={proxy.spki}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-gpu",
            "--mute-audio",
            # the cookie key from a fixed store: the desktop keyring may be locked, and Chrome
            # then waits for it before its first request
            "--password-store=basic",
            "about:blank",
        ]

        def fds() -> None:  # the child reads commands on 3 and writes answers on 4
            os.dup2(to_child_r, 3)
            os.dup2(from_child_w, 4)

        self.proc = subprocess.Popen(  # noqa: S603 - a fixed argv, no shell
            args,
            close_fds=False,  # 3 and 4 are made by dup2 in the child; Python's own are CLOEXEC
            preexec_fn=fds,  # noqa: PLW1509 - only dup2 before exec
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(to_child_r)
        os.close(from_child_w)
        self._buf = b""
        self._next_id = 0
        self.events: list[dict[str, Any]] = []
        self.session = ""
        target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        attached = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})
        self.session = attached["sessionId"]
        for domain in ("Page.enable", "Runtime.enable", "Log.enable"):
            self.call(domain)

    def _send(self, message: dict[str, Any]) -> None:
        os.write(self._to_child, json.dumps(message).encode() + b"\0")

    def _read(self, deadline: float) -> dict[str, Any]:
        while b"\0" not in self._buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise BrowserError("the browser did not answer in time")
            ready, _, _ = select.select([self._from_child], [], [], left)
            if ready:
                chunk = os.read(self._from_child, 1 << 20)
                if not chunk:
                    raise BrowserError("the browser closed its pipe")
                self._buf += chunk
        line, self._buf = self._buf.split(b"\0", 1)
        return json.loads(line)

    def call(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        self._next_id += 1
        message: dict[str, Any] = {"id": self._next_id, "method": method, "params": params or {}}
        if self.session:
            message["sessionId"] = self.session
        self._send(message)
        deadline = time.monotonic() + timeout
        while True:
            got = self._read(deadline)
            if got.get("id") == self._next_id:
                if "error" in got:
                    raise BrowserError(f"{method}: {got['error']}")
                return got.get("result", {})
            self.events.append(got)

    def wait_event(self, method: str, timeout: float = 30.0) -> dict[str, Any]:
        """The next DevTools event named ``method`` (earlier ones are kept in ``events``)."""
        deadline = time.monotonic() + timeout
        for index, event in enumerate(self.events):
            if event.get("method") == method:
                return self.events.pop(index)
        while True:
            got = self._read(deadline)
            if got.get("method") == method:
                return got
            self.events.append(got)

    def phone(self, width: int = 390, height: int = 844) -> None:
        """A phone's screen: ``width`` CSS pixels, touch, the mobile viewport rules."""
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 3, "mobile": True},
        )
        self.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})

    def open(self, url: str) -> None:
        self.events = [e for e in self.events if e.get("method") != "Page.loadEventFired"]
        self.call("Page.navigate", {"url": url})
        self.wait_event("Page.loadEventFired")

    def eval(self, expression: str, timeout: float = 30.0) -> Any:
        """The value of a JavaScript expression in the page (a promise is awaited)."""
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            timeout=timeout,
        )
        if "exceptionDetails" in result:
            raise BrowserError(json.dumps(result["exceptionDetails"])[:2000])
        return result["result"].get("value")

    def wait_for(self, condition: str, timeout_ms: int = 15000) -> Any:
        """Wait in the page until ``condition`` (an expression) is truthy; its value.

        The page is watched with a MutationObserver and its resize event, with a deadline, so the
        test waits for the page to change, never for a fixed time.
        """
        script = (
            "new Promise((resolve, reject) => {"
            f" const check = () => {{ try {{ return ({condition}); }}"
            " catch (e) { return null; } };"
            " const first = check(); if (first) { resolve(first); return; }"
            " const changed = () => { const v = check(); if (v) { observer.disconnect();"
            "   window.removeEventListener('resize', changed); clearTimeout(timer);"
            "   resolve(v); } };"
            " const observer = new MutationObserver(changed);"
            " window.addEventListener('resize', changed);"
            f" const timer = setTimeout(() => {{ observer.disconnect();"
            f"   reject(new Error('timed out waiting for: ' + {json.dumps(condition)})); }},"
            f" {timeout_ms});"
            " observer.observe(document, {subtree: true, childList: true, attributes: true,"
            "   characterData: true}); })"
        )
        return self.eval(script, timeout=timeout_ms / 1000 + 10)

    def problems(self) -> list[str]:
        """Script errors and policy violations the browser reported so far."""
        found = []
        for event in self.events:
            method = event.get("method")
            params = event.get("params", {})
            if method == "Runtime.exceptionThrown":
                found.append(json.dumps(params.get("exceptionDetails", {}))[:500])
            elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
                found.append(params["entry"].get("text", "")[:500])
        return found

    def close(self) -> None:
        try:
            self._send({"id": 0, "method": "Browser.close"})
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        os.close(self._to_child)
        os.close(self._from_child)


class BrowserRig:
    """A proxy and a browser for one person; closed together."""

    def __init__(self, binary: str, web_socket: Path, login: str):
        self._dir = tempfile.TemporaryDirectory(prefix="cc-browser-")
        base = Path(self._dir.name)
        self.proxy = PageProxy(web_socket, login, base)
        try:
            self.browser = Browser(binary, self.proxy, base / "profile")
        except BaseException:
            self.proxy.close()
            self._dir.cleanup()
            raise

    def url(self, path: str) -> str:
        return f"https://{PAGE}{path}"

    def close(self) -> None:
        try:
            self.browser.close()
        finally:
            self.proxy.close()
            self._dir.cleanup()
