"""A misbehaving peer for the link tests: a trusted key that sends events of its choosing.

It speaks the link protocol by hand over the same TLS setup a node uses, and
reads back the frames the node answers with.
"""

from __future__ import annotations

import json
import socket
import ssl
import time
from pathlib import Path
from typing import Any

from culture_chat.federation import tlsctx
from culture_chat.federation.trust import TrustList
from culture_chat.server.keys import NodeKey
from culture_chat.store.ids import new_epoch


class Rogue:
    def __init__(self, name: str, folder: Path):
        self.name = name  # what its hello says
        self.cert_name = name  # what its certificate (and so the trust list entry) says
        self.folder = folder
        self.key_path = folder / "node.key"
        self.key = NodeKey.load_or_create(self.key_path)
        self.epoch = new_epoch()
        self.seq = 0

    def entry(self) -> dict[str, str]:
        from culture_chat.federation.certs import trust_entry

        return trust_entry(self.key_path, self.cert_name)

    def event(
        self, etype: str, sender: dict, data: dict, *, origin: str | None = None, **extra: Any
    ) -> dict[str, Any]:
        """An event with id ``<origin>.<epoch>.<n>`` (default: this rogue), signed by this rogue."""
        self.seq += 1
        event = {
            "v": 1,
            "id": f"{origin or self.name}.{self.epoch}.{self.seq}",
            "type": etype,
            "hlc": {"wall_ms": int(time.time() * 1000), "logical": 0},
            "sender": sender,
            "data": data,
            **extra,
        }
        event["sig"] = self.key.sign(event)
        return event


class RogueFrames:
    """Frames over one TLS socket between the rogue and a node, written and read by hand."""

    def __init__(self, sock: ssl.SSLSocket):
        self.sock = sock
        self.buf = b""
        self.position = 0

    def greet(self, rogue: Rogue) -> None:
        self.send(
            {
                "frame": "hello",
                "protocol": 1,
                "node": rogue.name,
                "epoch": rogue.epoch,
                "software": "rogue 0",
            }
        )
        self.send({"frame": "resume"})

    def send(self, frame: dict[str, Any]) -> None:
        self.sock.sendall(json.dumps(frame).encode() + b"\n")

    def read(self, timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buf:
            self.sock.settimeout(max(0.01, deadline - time.monotonic()))
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("the node closed the link")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def until_bye(self, timeout: float = 10.0) -> dict[str, Any] | None:
        """Read until the node's ``bye``; ``None`` if it closed without one."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                frame = self.read(max(0.01, deadline - time.monotonic()))
            except ConnectionError:
                return None
            if frame.get("frame") == "bye":
                return frame

    def offer(self, event: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        """Send one event; return the node's ``refuse`` or ``ack`` for it."""
        self.position += 1
        self.send({"frame": "event", "position": self.position, "event": event})
        deadline = time.monotonic() + timeout
        while True:
            frame = self.read(max(0.01, deadline - time.monotonic()))
            if frame.get("frame") in ("refuse", "ack") and frame.get("position") == self.position:
                return frame  # a node sends refuse before its ack for the same position

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _context(rogue: Rogue, trusted: list[dict[str, str]], server: bool) -> ssl.SSLContext:
    cert = tlsctx.write_cert(rogue.key_path, rogue.cert_name, rogue.folder / "link.crt")
    trust = TrustList.from_entries(trusted)
    return tlsctx.context(server=server, cert=cert, key=rogue.key_path, trust=trust)


class RogueLink(RogueFrames):
    """One link from the rogue to a node, by hand."""

    def __init__(self, rogue: Rogue, port: int, trusted: list[dict[str, str]]):
        ctx = _context(rogue, trusted, server=False)
        raw = socket.create_connection(("127.0.0.1", port), timeout=10)
        super().__init__(ctx.wrap_socket(raw, server_hostname=None))
        self.greet(rogue)


class RogueServer:
    """The rogue listening on loopback, so a node that names it in ``peers.json`` dials it."""

    def __init__(self, rogue: Rogue, trusted: list[dict[str, str]]):
        from tests.federation_support import free_port

        self.rogue = rogue
        self.ctx = _context(rogue, trusted, server=True)
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", free_port()))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]

    def accept(self, timeout: float = 15.0) -> RogueFrames:
        """The next connection from a node, after TLS and with the rogue's hello sent."""
        self.listener.settimeout(timeout)
        raw, _ = self.listener.accept()
        raw.settimeout(timeout)
        link = RogueFrames(self.ctx.wrap_socket(raw, server_side=True))
        link.greet(self.rogue)
        return link

    def close(self) -> None:
        self.listener.close()
