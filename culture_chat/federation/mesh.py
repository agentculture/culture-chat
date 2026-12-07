"""This node's links: listen, dial, authenticate, keep one link per neighbour.

:func:`start` returns ``None`` (links off) unless a listen address is given or
the peers file names a node to dial. Then it writes the link certificate, reads
the trust list (an invalid one stops the node), listens, and dials each peer
with backoff from 1 to 60 seconds (:mod:`.dial`). Each connection gets a TLS
context made from the trust list as it is on disk at that moment.

Every :data:`TRUST_CHECK_EVERY` seconds the mesh reads the trust list and the
peers file again if they changed (:mod:`.watch`). A link whose peer left the
trust list, or whose key no longer matches the entry, is closed with ``bye``
``policy``; an invalid list closes every link. When the list gains a node, a
neighbour that sent events of that origin which were refused as
``unknown_origin`` has its link closed the same way, and the next link asks it
(``resume``) to replay from before the first of them. The point is kept on disk (design
record Decision 8, ``store/linkstate.py``): the gain moves the neighbour's cursor back to
it, so it holds across a restart, and an origin admitted while the node was stopped is
replayed when it starts. A peer removed from the peers file is no longer dialled, and a
link this node dialled to it is closed.

Events kept aside for a room this node was added to (Decision 7, ``replay.py``) are judged
when a ``room.scope`` admits the node, and again at start, for any a stop interrupted; one
admission at a time. A kept event older than ``replay.KEEP_FOR_MS`` is dropped at start and
every :data:`EXPIRE_EVERY` seconds. Rewind points are bounded: at most
``store.linkstate.MAX_REWIND_ORIGINS`` per neighbour, on disk and in memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import ssl
import time
from pathlib import Path
from typing import Any

from culture_chat.federation import replay, tlsctx
from culture_chat.federation.audit import Audit, write_status
from culture_chat.federation.dial import Dialler
from culture_chat.federation.link import Link
from culture_chat.federation.trust import TrustList, parse_address, read_peers
from culture_chat.federation.watch import PeersWatch, TrustWatch
from culture_chat.protocol.contract import problems
from culture_chat.protocol.framing import MAX_LINE, decode, encode
from culture_chat.server.node import SOFTWARE, Node
from culture_chat.store import Cursor, StoredEvent
from culture_chat.store.linkstate import MAX_REWIND_ORIGINS

log = logging.getLogger(__name__)

TRUST_CHECK_EVERY = 1.0
#: Seconds between two checks for kept events past their age.
EXPIRE_EVERY = 60.0
#: Connections accepted but not yet a link (TLS handshake and ``hello``); one more is
#: closed at once.
MAX_PENDING = 32


class Mesh:
    def __init__(self, node: Node, state: Path, key_path: Path, listen: str | None):
        self.node, self.state, self.key_path = node, state, key_path
        self.listen = parse_address(listen) if listen else None
        self.trust_path, self.peers_path = state / "trust.json", state / "peers.json"
        self.cert = state / "link.crt"
        self._trust_watch = TrustWatch(self.trust_path)
        self._peers_watch = PeersWatch(self.peers_path)
        self._noted: dict[str, set[str]] = {}  # per neighbour: origins with a rewind point
        self._admitting = asyncio.Lock()  # one admission of kept events at a time
        self._expired_at = 0.0
        self.links: dict[str, Link] = {}
        self.diallers: dict[str, Dialler] = {}
        self.audit = Audit(state)
        self._server: asyncio.base_events.Server | None = None
        self._tasks: list[asyncio.Task] = []
        self._pending = 0
        self.port: int | None = None
        self.stopping = False

    # -- trust, read again when the file changes -----------------------------------

    @property
    def trust(self) -> TrustList:
        return self.refresh_trust()

    def trusted_nodes(self) -> list[str]:
        """The names in the trust list as last read (no file is read here)."""
        return self._trust_watch.trust.names()

    def refresh_trust(self) -> TrustList:
        """The trust list as on disk now; closes the links a change no longer allows."""
        before = self._trust_watch.refresh()
        if before is not None:
            self._trust_changed(before)
        return self._trust_watch.trust

    def _trust_changed(self, before: TrustList) -> None:
        now, valid = self._trust_watch.trust, self._trust_watch.valid
        for link in tuple(self.links.values()):
            if not valid:
                link.close("policy", "this node's trust list is invalid")
            elif now.node_of(link.peer_der) != link.peer:
                link.close("policy", "revoked: no longer in this node's trust list")
        gained = set(now.names()) - set(before.names())
        if valid and gained:
            self._replay_refused(gained)

    def _replay_refused(self, gained: set[str]) -> None:
        """Move back, on disk, the cursor of each neighbour that sent events of a gained
        origin, and close its link so the next one resumes from there."""
        for origins in self._noted.values():
            origins.difference_update(gained)
        for peer in sorted(self.node.store.take_rewinds(gained)):
            link = self.links.get(peer)
            if link is not None:
                link.close("policy", "the trust list gained an origin; resuming from earlier")

    def note_unknown_origin(self, peer: str, origin: str, before: Cursor | None) -> None:
        """Write a rewind point once per pair (the store keeps only the first anyway); past
        ``MAX_REWIND_ORIGINS`` origins for one neighbour, none is written or remembered."""
        noted = self._noted.setdefault(peer, set())
        if origin in noted or len(noted) >= MAX_REWIND_ORIGINS:
            return
        if self.node.store.note_rewind(peer, origin, before):
            noted.add(origin)
        else:
            log.warning("no rewind point for %s's origin %s: the limit is reached", peer, origin)

    def resume_point(self, peer: str) -> Cursor | None:
        """Where the next link to ``peer`` asks it to replay from: the cursor on disk."""
        return self.node.store.cursor(peer)

    async def admit(self, room: str) -> list[str]:
        """Judge the events kept aside for ``room`` if a ``room.scope`` now admits this node."""
        async with self._admitting:
            return await replay.admit(self.node, room, self.trust, self._kept_refused)

    async def expire(self) -> int:
        """Drop the kept events older than ``replay.KEEP_FOR_MS``; returns how many."""
        async with self._admitting:
            self._expired_at = time.monotonic()
            dropped = self.node.store.expire_held(replay.KEEP_FOR_MS)
        if dropped:
            log.info("dropped %d kept events never admitted", dropped)
        return dropped

    def _kept_refused(self, via: str, code: str, event: dict[str, Any], detail: str) -> None:
        self.refuse(via, code, event, detail)

    def context(self, server: bool) -> ssl.SSLContext:
        return tlsctx.context(
            server=server, cert=self.cert, key=self.key_path, trust=self.refresh_trust()
        )

    # -- start and stop ------------------------------------------------------------

    async def start(self) -> None:
        tlsctx.write_cert(self.key_path, self.node.name, self.cert)
        TrustList.load(self.trust_path)  # raises: an invalid trust list stops the node
        read_peers(self.peers_path)  # raises: an invalid peers file stops the node
        self.node.listeners.append(self._on_stored)
        if self.listen:
            host, port = self.listen
            self._server = await asyncio.start_server(self._accept, host, port, limit=MAX_LINE)
            self.port = self._server.sockets[0].getsockname()[1]
        self._check_files()
        await self.expire()
        for room in self.node.store.held_rooms():  # kept, then stopped before judged
            await self.admit(room)
        self._tasks.append(asyncio.create_task(self._watch()))
        self.changed()

    async def stop(self) -> None:
        self.stopping = True
        if self._server is not None:
            self._server.close()
        for task in self._tasks:
            task.cancel()
        for dialler in self.diallers.values():
            dialler.stop()
        for link in tuple(self.links.values()):  # a snapshot: closing a link drops it from the dict
            link.close("shutdown")
            with contextlib.suppress(Exception):
                await asyncio.wait_for(link.writer.wait_closed(), 2)
        self.changed()

    def info(self) -> dict[str, Any]:
        return {"listen": f"{self.listen[0]}:{self.port}" if self.listen else None}

    # -- the files, checked every TRUST_CHECK_EVERY seconds ----------------------------

    async def _watch(self) -> None:
        while not self.stopping:
            await asyncio.sleep(TRUST_CHECK_EVERY)
            try:
                self._check_files()
                if time.monotonic() - self._expired_at >= EXPIRE_EVERY:
                    await self.expire()
            except Exception:  # a failed check must not end the watch
                log.exception("cannot check the trust list, the peers file or kept events")

    def _check_files(self) -> None:
        self.refresh_trust()
        if self._peers_watch.refresh():
            self._dial(self._peers_watch.peers)

    def _dial(self, peers: dict[str, tuple[str, int]]) -> None:
        for name, dialler in tuple(self.diallers.items()):
            if peers.get(name) != dialler.address:
                del self.diallers[name]
                dialler.stop()
                link = self.links.get(name)
                if link is not None and link.dialled_by == self.node.name:
                    link.close("policy", "this node no longer dials it")
        for name, address in peers.items():
            if name not in self.diallers:
                self.diallers[name] = Dialler(self, name, address)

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
        if self._pending >= MAX_PENDING:
            log.warning("closed a connection: %d handshakes are in progress", MAX_PENDING)
            writer.transport.abort()
            return
        self._pending += 1
        try:
            link = await self._accepted(reader, writer)
        except Exception:  # whatever the peer sent, the listener carries on
            log.exception("a connection failed before it became a link")
            writer.close()
            link = None
        finally:
            self._pending -= 1
        if link is not None:
            await link.run()

    async def _accepted(self, reader, writer) -> Link | None:
        try:
            await writer.start_tls(
                self.context(server=True), ssl_handshake_timeout=tlsctx.HANDSHAKE_TIMEOUT
            )
        except OSError as err:  # includes ssl.SSLError and TimeoutError
            log.info("refused a link before any frame: %s", err)
            writer.close()
            return None
        return await self.handshake(reader, writer, dialled_by=None, expect=None)

    async def handshake(self, reader, writer, *, dialled_by: str | None, expect: str | None):
        """Name the peer by its certificate, exchange ``hello``; the registered link or ``None``.

        A certificate the trust list does not hold exactly is closed before any frame is read.
        """
        der = tlsctx.peer_der(writer.get_extra_info("ssl_object"))
        peer = self.refresh_trust().node_of(der)
        if peer is None or peer == self.node.name or (expect and peer != expect):
            log.info("refused a link: the peer's certificate is not %s", expect or "trusted")
            writer.close()
            return None
        writer.write(encode(self._hello()))
        try:
            hello = decode(await asyncio.wait_for(reader.readline(), tlsctx.HANDSHAKE_TIMEOUT))
        except (ValueError, OSError):  # includes FrameError, TimeoutError, ConnectionError
            writer.close()
            return None
        bye = _hello_problem(hello, peer)
        if bye is not None:
            writer.write(encode({"frame": "bye", "reason": bye[0], "detail": bye[1]}))
            writer.close()
            return None
        link = Link(self, peer, reader, writer, dialled_by or peer, hello["epoch"], der)
        if not self._register(link):
            link.close("policy", "a link to this node is already up")
            return None
        return link

    def _hello(self) -> dict[str, Any]:
        return {
            "frame": "hello",
            "protocol": 1,
            "node": self.node.name,
            "epoch": self.node.epoch,
            "software": SOFTWARE,
        }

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


def _hello_problem(hello: dict[str, Any], peer: str) -> tuple[str, str] | None:
    """The ``bye`` (reason, detail) a bad ``hello`` gets, or ``None``."""
    if hello.get("frame") == "hello" and hello.get("protocol") != 1:
        return "unsupported_version", "this node speaks protocol 1"
    if problems("link.json#/$defs/hello", hello):
        return "protocol_error", "the first frame must be a valid hello"
    if hello["node"] != peer:
        return "policy", f"the trust list names this key {peer}, not {hello['node']}"
    return None


async def start(node: Node, state: Path, key_path: Path, listen: str | None) -> Mesh | None:
    """Start this node's links, or return ``None`` when none are configured."""
    if not listen and not read_peers(state / "peers.json"):
        return None
    mesh = Mesh(node, state, key_path, listen)
    await mesh.start()
    return mesh
