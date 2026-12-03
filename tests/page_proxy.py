"""A stand-in for the private network's HTTPS proxy, for the browser tests.

It listens on a loopback port the OS chooses, speaks TLS with a certificate made for
:data:`tests.web_support.PAGE` (the browser trusts it by its key hash only), removes any identity
header the browser sent, adds ``Tailscale-User-Login`` for the person the test names, and passes
the bytes to the web program's Unix socket. It counts the requests it passed, by path (counted
when they arrive), and the event streams open now, so a test counts streams where the server
sees them; ``streams_pass`` can hold a new event stream before it reaches the program.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import select
import socket
import ssl
import threading
import time
from collections import Counter
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tests.web_support import PAGE

EVENTS_PATH = "/api/events"
IDENTITY_HEADERS = (b"tailscale-user-login", b"tailscale-user-name", b"tailscale-user-profile-pic")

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
    """The request head as the real proxy sends it to a ``unix:`` target (seen 2026-12-03).

    The browser's identity and forwarding headers are dropped, ``Host`` becomes ``localhost``
    and the browser's own Host goes in ``X-Forwarded-Host``, beside the proxy's user statement.
    """
    lines = head.split(b"\r\n")
    kept, asked = [], b""
    for line in lines[1:]:
        name = line.split(b":", 1)[0].strip().lower()
        if name == b"host":
            asked = line.split(b":", 1)[1].strip()
        elif line and name not in IDENTITY_HEADERS and not name.startswith(b"x-forwarded-"):
            kept.append(line)
    target = lines[0].split(b" ")[1].decode("latin-1") if b" " in lines[0] else ""
    out = [
        lines[0],
        b"Host: localhost",
        *kept,
        b"Tailscale-User-Login: " + login.encode(),
        b"X-Forwarded-Host: " + asked,
        b"X-Forwarded-Proto: https",
    ]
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
