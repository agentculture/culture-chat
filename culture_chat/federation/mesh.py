"""This node's links: listen, dial, authenticate, keep one link per neighbour.

:func:`start` returns ``None`` (links off) unless a listen address is given or
the peers file names a node to dial. Then it writes the link certificate, reads
the trust list (an invalid one stops the node), listens, and dials each peer
with backoff from 1 to 60 seconds. Each connection gets a TLS context made from
the trust list as it is on disk at that moment.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import ssl
from pathlib import Path
from typing import Any

from culture_chat.federation import tlsctx
from culture_chat.federation.audit import Audit, write_status
from culture_chat.federation.link import Link
from culture_chat.federation.trust import TrustList, parse_address, read_peers
from culture_chat.protocol.contract import problems
from culture_chat.protocol.framing import MAX_LINE, decode, encode
from culture_chat.server.node import SOFTWARE, Node
from culture_chat.store import StoredEvent

log = logging.getLogger(__name__)

BACKOFF_MIN, BACKOFF_MAX = 1.0, 60.0


class Mesh:
    def __init__(self, node: Node, state: Path, key_path: Path, listen: str | None):
        self.node, self.state, self.key_path = node, state, key_path
        self.listen = parse_address(listen) if listen else None
        self.trust_path, self.peers_path = state / "trust.json", state / "peers.json"
        self.cert = state / "link.crt"
        self._trust: TrustList = TrustList([])
        self._trust_mtime: int | None = None
        self.links: dict[str, Link] = {}
        self.audit = Audit(state)
        self._server: asyncio.base_events.Server | None = None
        self._tasks: list[asyncio.Task] = []
        self.port: int | None = None
        self.stopping = False

    # -- trust, read again when the file changes -----------------------------------

    @property
    def trust(self) -> TrustList:
        try:
            mtime = self.trust_path.stat().st_mtime_ns
        except FileNotFoundError:
            mtime = None
        if mtime != self._trust_mtime:
            try:
                self._trust = TrustList.load(self.trust_path)
            except ValueError:  # refuse every peer until the file is fixed
                log.exception("the trust list is invalid, every peer is refused")
                self._trust = TrustList([])
            self._trust_mtime = mtime
        return self._trust

    def _context(self, server: bool) -> ssl.SSLContext:
        return tlsctx.context(server=server, cert=self.cert, key=self.key_path, trust=self.trust)

    # -- start and stop ------------------------------------------------------------

    async def start(self) -> None:
        tlsctx.write_cert(self.key_path, self.node.name, self.cert)
        TrustList.load(self.trust_path)  # raises: an invalid trust list stops the node
        peers = read_peers(self.peers_path)
        self.node.listeners.append(self._on_stored)
        if self.listen:
            host, port = self.listen
            self._server = await asyncio.start_server(self._accept, host, port, limit=MAX_LINE)
            self.port = self._server.sockets[0].getsockname()[1]
        for name, address in peers:
            self._tasks.append(asyncio.create_task(self._dial_loop(name, address)))
        self.changed()

    async def stop(self) -> None:
        self.stopping = True
        if self._server is not None:
            self._server.close()
        for task in self._tasks:
            task.cancel()
        for link in tuple(self.links.values()):  # a snapshot: closing a link drops it from the dict
            link.close("shutdown")
            with contextlib.suppress(Exception):
                await asyncio.wait_for(link.writer.wait_closed(), 2)
        self.changed()

    def info(self) -> dict[str, Any]:
        return {"listen": f"{self.listen[0]}:{self.port}" if self.listen else None}

    # -- what links report ---------------------------------------------------------

    def _on_stored(self, stored: StoredEvent) -> None:
        for link in self.links.values():
            link.wake.set()

    def refuse(self, peer: str, code: str, event: Any, detail: str) -> None:
        self.audit.refusal(peer, code, event, detail)
        self.changed()

    def changed(self) -> None:
        links = {
            peer: {
                "caught_up": link.caught_up,
                "dialled_by": link.dialled_by,
                "epoch": link.peer_epoch,
            }
            for peer, link in sorted(self.links.items())
        }
        status = {
            "node": self.node.name,
            "epoch": self.node.epoch,
            "pid": os.getpid(),
            "running": not self.stopping,
            "listen": self.info()["listen"],
            "links": {} if self.stopping else links,
            "refused": dict(sorted(self.audit.refused.items())),
            "clock_skew": self.audit.skewed,
        }
        try:
            write_status(self.state, status)
        except OSError as err:
            log.warning("cannot write the links status: %s", err)

    def dropped(self, link: Link) -> None:
        if self.links.get(link.peer) is link:
            del self.links[link.peer]
            self.changed()

    # -- connections ---------------------------------------------------------------

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await writer.start_tls(
                self._context(server=True), ssl_handshake_timeout=tlsctx.HANDSHAKE_TIMEOUT
            )
        except OSError as err:  # includes ssl.SSLError and TimeoutError
            log.info("refused a link before any frame: %s", err)
            writer.close()
            return
        await self._handshake(reader, writer, dialled_by=None, expect=None)

    async def _dial_loop(self, name: str, address: tuple[str, int]) -> None:
        backoff = BACKOFF_MIN
        while not self.stopping:
            held = self.links.get(name)
            if held is not None:
                await held.done.wait()
                backoff = BACKOFF_MIN
            else:
                try:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(
                            address[0],
                            address[1],
                            ssl=self._context(server=False),
                            server_hostname="",
                            ssl_handshake_timeout=tlsctx.HANDSHAKE_TIMEOUT,
                            limit=MAX_LINE,
                        ),
                        tlsctx.HANDSHAKE_TIMEOUT * 2,
                    )
                except OSError as err:  # includes ssl.SSLError and TimeoutError
                    log.info("cannot reach %s: %s", name, err)
                else:
                    if await self._handshake(
                        reader, writer, dialled_by=self.node.name, expect=name
                    ):
                        backoff = BACKOFF_MIN
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)

    async def _handshake(self, reader, writer, *, dialled_by: str | None, expect: str | None):
        """Name the peer by its certificate, exchange ``hello``, then run the link.

        Returns whether a link ran. A certificate the trust list does not hold
        exactly is closed before any frame is read.
        """
        peer = self.trust.node_of(tlsctx.peer_der(writer.get_extra_info("ssl_object")))
        if peer is None or peer == self.node.name or (expect and peer != expect):
            log.info("refused a link: the peer's certificate is not %s", expect or "trusted")
            writer.close()
            return False
        writer.write(
            encode(
                {
                    "frame": "hello",
                    "protocol": 1,
                    "node": self.node.name,
                    "epoch": self.node.epoch,
                    "software": SOFTWARE,
                }
            )
        )
        try:
            hello = decode(await asyncio.wait_for(reader.readline(), tlsctx.HANDSHAKE_TIMEOUT))
        except (ValueError, OSError):  # includes FrameError, TimeoutError, ConnectionError
            writer.close()
            return False
        bye = None
        if hello.get("frame") == "hello" and hello.get("protocol") != 1:
            bye = ("unsupported_version", "this node speaks protocol 1")
        elif problems("link.json#/$defs/hello", hello):
            bye = ("protocol_error", "the first frame must be a valid hello")
        elif hello["node"] != peer:
            bye = ("policy", f"the trust list names this key {peer}, not {hello['node']}")
        if bye is not None:
            writer.write(encode({"frame": "bye", "reason": bye[0], "detail": bye[1]}))
            writer.close()
            return False
        link = Link(self, peer, reader, writer, dialled_by or peer, hello["epoch"])
        if not self._register(link):
            link.close("policy", "a link to this node is already up")
            return False
        await link.run()
        return True

    def _register(self, link: Link) -> bool:
        """One link per neighbour; when both dial at once, keep the one dialled by the
        node whose name sorts first. A newer link from the same dialler replaces the old."""
        old = self.links.get(link.peer)
        if old is not None and not old.closed:
            first = min(self.node.name, link.peer)
            if link.dialled_by != old.dialled_by and link.dialled_by != first:
                return False
            old.close("policy", "replaced by a newer link")
        self.links[link.peer] = link
        self.changed()
        return True


async def start(node: Node, state: Path, key_path: Path, listen: str | None) -> Mesh | None:
    """Start this node's links, or return ``None`` when none are configured."""
    if not listen and not read_peers(state / "peers.json"):
        return None
    mesh = Mesh(node, state, key_path, listen)
    await mesh.start()
    return mesh
