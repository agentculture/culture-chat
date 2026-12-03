"""The web program in tests: a real ``culture-chat web`` process, raw HTTP over its Unix socket.

Requests are written by hand on a plain ``AF_UNIX`` socket so a test can send any shape,
malformed ones included, and read exactly what the program answered. :class:`NodeTap` sits
between the web program and a real node and counts every frame the web program sends, so a
test can show that a refused request reached nothing.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from tests.db_roles_support import WEB_ROLE, login_as
from tests.person_support import WEB
from tests.server_support import Node, _read_line, short_dir

PAGE = "chat.example.com"
ORIGIN = f"https://{PAGE}"
LOGIN = "Tailscale-User-Login"
COOKIE = "__Host-culture-chat-session"


@dataclass
class Web:
    socket: Path
    proc: subprocess.Popen
    ready: dict
    err: Path

    def stderr_text(self) -> str:
        try:
            return self.err.read_text("utf-8", errors="replace")
        except OSError:
            return ""


@dataclass
class Resp:
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    def header(self, name: str) -> str | None:
        found = [v for k, v in self.headers if k.lower() == name.lower()]
        return found[0] if found else None

    def all(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]

    def json(self) -> dict:
        return json.loads(self.body)


def web_command(listen: Path, config: Path, node_socket: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "culture_chat",
        "web",
        "--listen-unix",
        str(listen),
        "--config",
        str(config),
        "--socket",
        str(node_socket),
        "--json",
    ]


def web_env(node: Node | None, dsn: str | None, account: str = WEB) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "CULTURE_CHAT_PG_DSN"}
    env["CULTURE_CHAT_AGENT"] = account
    env.setdefault("CULTURE_CHAT_DATABASE_WAIT", "0")  # a start that fails, fails at once
    env["CULTURE_CHAT_CREDENTIAL"] = node.secrets.get(account, "") if node else "none"
    if node is not None:  # the state the web program shares with the compact program
        env["CULTURE_CHAT_STATE_DIR"] = str(node.state)
    if dsn is not None:
        env["CULTURE_CHAT_PG_DSN"] = dsn
    return env


@contextmanager
def running_web(
    node_socket: Path,
    env: dict[str, str],
    config: dict | None = None,
) -> Iterator[Web]:
    """A ``culture-chat web`` process on a socket in a fresh 0700 directory."""
    with short_dir() as base:
        os.chmod(base, 0o700)
        listen, conf, err = base / "web.sock", base / "web.json", base / "web.err"
        conf.write_text(json.dumps(config if config is not None else on()))
        with open(err, "ab") as stderr:
            proc = subprocess.Popen(
                web_command(listen, conf, node_socket),
                stdout=subprocess.PIPE,
                stderr=stderr,
                env=env,
            )
        try:
            try:
                ready = json.loads(_read_line(proc, 20.0))
            except Exception as exc:
                exc.add_note(err.read_text("utf-8", errors="replace"))
                raise
            yield Web(listen, proc, ready, err)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            proc.stdout.close()


@contextmanager
def web_on_node(
    dsn: str,
    config: dict | None = None,
    *,
    tap: bool = False,
    node_env: dict | None = None,
    agents: tuple[str, ...] = (),
    owners: dict[str, str] | None = None,
) -> Iterator[tuple[Node, Web, NodeTap | None]]:
    """A node with a database, and a web program signed in to it as ``thor-web``, connected to
    the database as a login role of the web role (``dsn`` is the admin's address).

    With ``tap`` the web program reaches the node through a :class:`NodeTap`; ``agents`` are
    more accounts on the node, beside alice, bob and the web program's; ``owners`` makes an
    account the personal agent of a person.
    """
    from tests.person_support import person_node

    with person_node(
        dsn, ("thor-alice", "thor-bob", WEB, *agents), env=node_env, owners=owners
    ) as node:
        tapped = NodeTap(node.socket, node.socket.parent / "tap.sock") if tap else None
        target = tapped.path if tapped else node.socket
        try:
            with (
                login_as(dsn, dsn, WEB_ROLE) as web_dsn,
                running_web(target, web_env(node, web_dsn), config) as web,
            ):
                yield node, web, tapped
        finally:
            if tapped:
                tapped.close()


def on(**extra) -> dict:
    """The configuration with the private network proof turned on for :data:`PAGE`."""
    return {"public_name": PAGE, "proof": "private_network", **extra}


#: The configuration behind a proxy that replaces ``X-Forwarded-Host`` (``tests/page_proxy.py``).
BEHIND_PROXY = on(forwarded_host=True)


# -- raw HTTP ----------------------------------------------------------------------


def dial(path: Path, timeout: float = 10.0) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(str(path))
    return sock


def build(method: str, target: str, headers: list[tuple[str, str]], body: bytes = b"") -> bytes:
    lines = [f"{method} {target} HTTP/1.1"] + [f"{k}: {v}" for k, v in headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def exchange(path: Path, raw: bytes, timeout: float = 10.0) -> Resp:
    """Send ``raw`` bytes, read to the end of the connection, parse the response."""
    with dial(path, timeout) as sock:
        sock.sendall(raw)
        data = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    return parse(data)


def parse(data: bytes) -> Resp:
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers = [tuple(x.strip() for x in line.split(":", 1)) for line in lines[1:] if line]
    return Resp(status, headers, body)  # type: ignore[arg-type]


def person_headers(
    email: str | None,
    cookie: str | None = None,
    *,
    origin: str | None = ORIGIN,
    host: str = PAGE,
    extra: list[tuple[str, str]] | None = None,
    forwarded: bool = False,
) -> list[tuple[str, str]]:
    """A person's request headers; ``forwarded``: as the real proxy sends them, with its own
    ``Host`` and the page's name in ``X-Forwarded-Host``."""
    headers = [("Host", "localhost"), ("X-Forwarded-Host", host)] if forwarded else [("Host", host)]
    if origin is not None:
        headers.append(("Origin", origin))
    if email is not None:
        headers.append((LOGIN, email))
    if cookie is not None:
        headers.append(("Cookie", f"{COOKIE}={cookie}"))
    return headers + (extra or [])


def call(
    web: Web,
    method: str,
    target: str,
    email: str | None,
    cookie: str | None = None,
    body: dict | None = None,
    **kw,
) -> Resp:
    data = json.dumps(body).encode() if body is not None else b""
    extra = list(kw.pop("extra", None) or [])
    if body is not None or method == "POST":
        extra += [("Content-Type", "application/json"), ("Content-Length", str(len(data)))]
    headers = person_headers(email, cookie, extra=extra, **kw)
    return exchange(web.socket, build(method, target, headers, data))


def cookie_of(resp: Resp) -> str:
    for value in resp.all("Set-Cookie"):
        name, _, rest = value.partition("=")
        if name == COOKIE:
            return rest.split(";", 1)[0]
    raise AssertionError(f"no session cookie in {resp.headers}")


def sign_in(web: Web, email: str) -> str:
    resp = call(web, "POST", "/api/session", email)
    assert resp.status == 200, (resp.status, resp.body)
    return cookie_of(resp)


def sign_in_forwarded(web: Web, email: str) -> str:
    """Sign in as the real proxy sends it: ``Host: localhost`` and the page in the header."""
    resp = call(web, "POST", "/api/session", email, forwarded=True)
    assert resp.status == 200, (resp.status, resp.body)
    return cookie_of(resp)


# -- event streams -----------------------------------------------------------------


class Stream:
    """One open event stream: the socket and the events read from it so far."""

    def __init__(
        self,
        web: Web,
        email: str,
        cookie: str,
        rcvbuf: int | None = None,
        *,
        forwarded: bool = False,
    ):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if rcvbuf is not None:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.sock.settimeout(10.0)
        self.sock.connect(str(web.socket))
        headers = person_headers(email, cookie, forwarded=forwarded)
        self.sock.sendall(build("POST", "/api/events", headers))
        self.buf = b""
        self.status = 0

    def head(self) -> int:
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("the stream closed before its head")
            self.buf += chunk
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        self.response = parse(head + b"\r\n\r\n")
        self.status = self.response.status
        return self.status

    def next(self) -> tuple[str, str]:
        """The next server-sent event as (event name, data); comments are skipped."""
        while True:
            while b"\n\n" not in self.buf:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise ConnectionError("the stream ended")
                self.buf += chunk
            block, self.buf = self.buf.split(b"\n\n", 1)
            name, data = "message", []
            for line in block.decode().split("\n"):
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    data.append(line[6:])
            if data:
                return name, "\n".join(data)

    def chat_until(self, text: str) -> list[dict]:
        """The chat events up to the one whose message text is ``text``."""
        seen = []
        while True:
            name, data = self.next()
            if name != "chat":
                continue
            event = json.loads(data)["event"]
            seen.append(event)
            if event.get("data", {}).get("text") == text:
                return seen

    def close(self) -> None:
        self.sock.close()


# -- a tap between the web program and the node ------------------------------------


class NodeTap:
    """A Unix socket proxy in front of the node that keeps every line the web program sends."""

    def __init__(self, node_socket: Path, path: Path):
        self.node_socket, self.path = node_socket, path
        self.lines: list[dict] = []
        self._lock = threading.Lock()
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(str(path))
        os.chmod(path, 0o600)
        self._listener.listen(128)
        threading.Thread(target=self._accept, daemon=True).start()

    def frames(self) -> list[dict]:
        with self._lock:
            return list(self.lines)

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self._listener.accept()
            except OSError:
                return
            far = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            far.connect(str(self.node_socket))
            threading.Thread(target=self._pump, args=(near, far, True), daemon=True).start()
            threading.Thread(target=self._pump, args=(far, near, False), daemon=True).start()

    def _pump(self, src: socket.socket, dst: socket.socket, from_web: bool) -> None:
        buf = b""
        try:
            while True:
                chunk = src.recv(65536)
                if not chunk:
                    break
                if from_web:
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        with self._lock:
                            self.lines.append(json.loads(line))
                dst.sendall(chunk)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self) -> None:
        self._listener.close()
