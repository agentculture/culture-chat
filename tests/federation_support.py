"""Several real node processes on one host, linked over TLS on loopback, for the link tests.

Each node gets its own state directory with a node key, an agent account, a
trust list naming every node of the mesh, and a peers file naming the nodes it
dials. A link may run through a :class:`Proxy` so a test can cut and restore it.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from culture_chat.federation.certs import trust_entry
from culture_chat.server.accounts import Accounts
from culture_chat.server.keys import NodeKey
from tests.server_support import READY_TIMEOUT, _read_line, short_dir, stop_node

LINK_TIMEOUT = 30.0


_LOW, _WIDTH = 10000, 300  # below the kernel's ephemeral range (32768 to 60999)


def _worker() -> int:
    name = os.environ.get("PYTEST_XDIST_WORKER", "gw0")
    return int(name[2:]) % 70 if name[2:].isdigit() else 0


_NEXT = [secrets.randbelow(_WIDTH)]


def free_port() -> int:
    """A loopback port nothing holds now, from a block of this xdist worker alone.

    The port is written into trust and peer files before the node binds it, so it
    is released in between. The kernel's own choice (``bind`` to 0) comes from the
    ephemeral range, where any outgoing connection may take it first, and a random
    choice shared by several workers collides between them (EADDRINUSE at the
    node's start: 3 failures in about 50 runs of the suite under load). Each worker
    counts up in its own block of 300 ports below that range.
    """
    for _ in range(_WIDTH):
        port = _LOW + _worker() * _WIDTH + _NEXT[0]
        _NEXT[0] = (_NEXT[0] + 1) % _WIDTH
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free loopback port in this worker's block")


def eventually(check: Callable[[], Any], timeout: float = LINK_TIMEOUT, what: str = "") -> Any:
    """Poll ``check`` until it returns a truthy value; fail with ``what`` after ``timeout``."""
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what or check}")
        time.sleep(0.05)


@dataclass
class MeshNode:
    name: str
    base: Path
    port: int
    secret: str = ""
    proc: Any = None
    ready: dict = field(default_factory=dict)
    #: Another build to run (the released 0.12.3): its import path, used as ``PYTHONPATH``
    #: and as the working directory, so ``python -m culture_chat`` is that build.
    build: Path | None = None

    @property
    def state(self) -> Path:
        return self.base / "state"

    @property
    def socket(self) -> Path:
        return self.base / "run" / "node.sock"

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def agent(self) -> str:
        return f"{self.name}-agent"

    def start(self) -> None:
        import subprocess
        import sys

        self.proc = subprocess.Popen(
            [sys.executable, "-m", "culture_chat", "server", "run", "--node", self.name]
            + ["--socket", str(self.socket), "--state-dir", str(self.state)]
            + ["--listen", f"127.0.0.1:{self.port}", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **self._build_env(),
        )
        self.ready = json.loads(_read_line(self.proc, READY_TIMEOUT))

    def _build_env(self) -> dict[str, Any]:
        if self.build is None:
            return {}
        env = {k: v for k, v in os.environ.items() if k != "CULTURE_CHAT_PG_DSN"}
        env["PYTHONPATH"] = str(self.build)  # ahead of this checkout's editable install
        return {"env": env, "cwd": self.build}

    def stop(self) -> None:
        if self.proc is not None:
            stop_node(self.proc)
            self.proc.stdout.close()
            self.proc.stderr.close()
            self.proc = None

    def kill(self) -> None:
        """kill -9: no shutdown of any kind."""
        os.kill(self.proc.pid, signal.SIGKILL)
        self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()
        self.proc = None

    def client(self):
        from culture_chat.client import Client

        return Client.connect(self.agent, self.secret, socket_path=self.socket, timeout=15.0)

    # -- reading the node's store from outside (read-only) ------------------------

    def rows(self, sql: str, args: tuple = ()) -> list[tuple]:
        uri = f"file:{self.state / 'node.db'}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def holds(self, event_id: str) -> bool:
        return bool(self.rows("SELECT 1 FROM log WHERE id = ?", (event_id,)))

    def texts(self, room: str) -> list[str]:
        rows = self.rows(
            "SELECT json_extract(raw, '$.data.text') FROM log "
            "WHERE type = 'message.post' AND room = ? ORDER BY okey",
            (room,),
        )
        return [r[0] for r in rows]

    def event(self, event_id: str) -> dict | None:
        rows = self.rows("SELECT raw FROM log WHERE id = ?", (event_id,))
        return json.loads(rows[0][0]) if rows else None

    def status(self) -> dict:
        try:
            return json.loads((self.state / "links-status.json").read_text())
        except (OSError, ValueError):
            return {}

    def linked(self, peer: str) -> bool:
        link = self.status().get("links", {}).get(peer)
        return bool(link and link.get("caught_up"))

    def refusals(self) -> list[dict]:
        try:
            text = (self.state / "refusals.jsonl").read_text()
        except OSError:
            return []
        return [json.loads(line) for line in text.splitlines() if line.strip()]


class Proxy:
    """A TCP relay on loopback that a test can cut (drop every connection) and restore."""

    def __init__(self, target_port: int):
        self.target = target_port
        self.port = free_port()
        self._lock = threading.Lock()
        self._socks: list[socket.socket] = []
        self._listener: socket.socket | None = None
        self.restore()

    def restore(self) -> None:
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.port))
        listener.listen(8)
        self._listener = listener
        threading.Thread(target=self._accept, args=(listener,), daemon=True).start()

    def _accept(self, listener: socket.socket) -> None:
        while True:
            try:
                inbound, _ = listener.accept()
            except OSError:
                return
            try:
                outbound = socket.create_connection(("127.0.0.1", self.target), timeout=5)
            except OSError:
                inbound.close()
                continue
            with self._lock:
                self._socks += [inbound, outbound]
            for a, b in ((inbound, outbound), (outbound, inbound)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                chunk = src.recv(65536)
                if not chunk:
                    break
                dst.sendall(chunk)
        except OSError:
            pass
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def cut(self) -> None:
        if self._listener is not None:
            try:
                self._listener.shutdown(socket.SHUT_RDWR)  # wakes the thread in accept()
            except OSError:
                pass
            self._listener.close()
            self._listener = None
        with self._lock:
            socks, self._socks = self._socks, []
        for s in socks:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


@dataclass
class Mesh:
    nodes: dict[str, MeshNode]
    proxies: dict[tuple[str, str], Proxy]

    def __getitem__(self, name: str) -> MeshNode:
        return self.nodes[name]

    def wait_linked(self, links: list[tuple[str, str]]) -> None:
        for x, y in links:
            eventually(lambda: self[x].linked(y) and self[y].linked(x), what=f"link {x}-{y}")


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value, indent=1) + "\n")


@contextmanager
def mesh(
    names: tuple[str, ...],
    links: list[tuple[str, str]],
    *,
    proxied: tuple[tuple[str, str], ...] = (),
    extra_trust: list[dict] | None = None,
    start: bool = True,
) -> Iterator[Mesh]:
    """Nodes ``names``; for each ``(x, y)`` in ``links``, ``x`` dials ``y`` (through a proxy
    when the pair is in ``proxied``). Every node trusts every node of the mesh."""
    with ExitStack() as stack:
        nodes = {}
        for name in names:
            base = stack.enter_context(short_dir())
            node = MeshNode(name, base, free_port())
            NodeKey.load_or_create(node.state / "node.key")
            node.secret = Accounts(node.state / "accounts.json").add(node.agent)
            nodes[name] = node
        trust = [trust_entry(n.state / "node.key", n.name) for n in nodes.values()]
        trust += extra_trust or []
        proxies = {pair: Proxy(nodes[pair[1]].port) for pair in proxied}
        for node in nodes.values():
            write_json(node.state / "trust.json", [t for t in trust if t["node"] != node.name])
            dials = []
            for x, y in links:
                if x == node.name:
                    port = proxies[(x, y)].port if (x, y) in proxies else nodes[y].port
                    dials.append({"node": y, "address": f"127.0.0.1:{port}"})
            write_json(node.state / "peers.json", dials)
        the_mesh = Mesh(nodes, proxies)
        try:
            if start:
                for node in nodes.values():
                    node.start()
                the_mesh.wait_linked(links)
            yield the_mesh
        finally:
            for node in nodes.values():
                node.stop()
            for proxy in proxies.values():
                proxy.cut()


def everyone(m: Mesh, room: str) -> None:
    """Every node's agent joins ``room``, and every node holds every join."""
    joins = []
    for node in m.nodes.values():
        eventually(lambda: node.holds(room), what=f"{node.name} holds room {room}")
        with node.client() as c:
            joins.append(c.join(room))
    for node in m.nodes.values():
        for join in joins:
            eventually(lambda: node.holds(join), what=f"{node.name} holds join {join}")


def mesh_room(node: MeshNode, name: str, scope_nodes: list[str] | None = None) -> str:
    scope = {"mode": "listed", "nodes": scope_nodes} if scope_nodes else {"mode": "mesh"}
    with node.client() as c:
        return c.create_room(name, scope=scope)
