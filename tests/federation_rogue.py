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


class RogueLink:
    """One link from the rogue to a node, by hand."""

    def __init__(self, rogue: Rogue, port: int, trusted: list[dict[str, str]]):
        cert = tlsctx.write_cert(rogue.key_path, rogue.cert_name, rogue.folder / "link.crt")
        trust = TrustList.from_entries(trusted)
        ctx = tlsctx.context(server=False, cert=cert, key=rogue.key_path, trust=trust)
        raw = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.sock: ssl.SSLSocket = ctx.wrap_socket(raw, server_hostname=None)
        self.buf = b""
        self.position = 0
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
