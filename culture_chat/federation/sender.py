"""The sending half of a link: this node's log streamed to the neighbour (``link.py``).

On ``resume`` it replays from the event after the neighbour's cursor (or the whole log, after
``resync``) up to the last position at that moment, sends ``caught_up``, and then follows the
log live. A ``room.scope`` that adds the neighbour to a room whose creation it was not sent on
this connection starts a replay of that room (design record Decision 7, ``replay.py``): the
sender waits until every event sent is acknowledged, sends ``resync`` ``scope_added`` and the
room's events from its log, the creation first, up to that ``room.scope``, then carries on.
A creation the neighbour is not in, reached in the ordinary pass, gets ``resync``
``scope_added`` just before it.
"""

from __future__ import annotations

import asyncio
import collections
import itertools
from typing import TYPE_CHECKING, Any

from culture_chat.federation import checks, replay
from culture_chat.protocol.contract import ROOM_CREATE, ROOM_SCOPE

if TYPE_CHECKING:
    from culture_chat.federation.mesh import Mesh
    from culture_chat.server.node import Node
    from culture_chat.store import Store

MAX_UNACKED = 1024


class LinkSender:
    """The sender methods of :class:`~culture_chat.federation.link.Link`."""

    mesh: Mesh
    node: Node
    store: Store
    peer: str
    peer_der: bytes | None
    writer: asyncio.StreamWriter
    closed: bool
    wake: asyncio.Event
    acked: asyncio.Event
    unacked: collections.deque[int]
    arrived: collections.OrderedDict[str, None]
    sent_creates: set[str]

    def write(self, frame: dict[str, Any]) -> None:  # pragma: no cover - the link's own
        raise NotImplementedError

    async def _send(self, resume: dict[str, Any]) -> None:
        start = 0
        after = resume.get("after")
        if after:
            if after["position"] > self.store.last_position():
                self.write({"frame": "resync", "reason": "position_unknown"})
            elif self.store.id_at(after["position"]) != after["id"]:
                self.write({"frame": "resync", "reason": "id_mismatch"})
            else:
                start = after["position"]
        head = self.store.last_position()
        await self._stream(start, head)
        self.write({"frame": "caught_up", "position": head})
        upto = head
        while not self.closed:
            self.wake.clear()
            last = self.store.last_position()
            if last > upto:
                await self._stream(upto, last)
                upto = last
                continue
            await self.wake.wait()

    async def _stream(self, after: int, upto: int) -> None:
        while not self.closed:
            batch = list(itertools.islice(self.store.iter_log(after, upto), 256))
            if not batch:
                return
            for stored in batch:
                after = stored.position
                if not await self._stream_one(stored):
                    return
            await self.writer.drain()

    async def _stream_one(self, stored: Any) -> bool:
        """Send one stored event, or replay its room; ``False`` once the pass must end."""
        if not self._should_send(stored):
            return True
        if self._adds_peer(stored):
            return await self._replay_room(stored)
        if not await self._await_window():
            return False
        self._announce(stored)
        await self._send_event(stored)
        return True

    def _announce(self, stored: Any) -> None:
        """``resync`` ``scope_added`` just before each creation the peer is not in (positions
        keep rising), so it keeps that room aside until a ``room.scope`` admits it."""
        if replay.leaves_out(stored.event, self.peer, self.mesh.trust, self.node.name):
            self.write({"frame": "resync", "reason": "scope_added"})

    def _adds_peer(self, stored: Any) -> bool:
        """A ``room.scope`` adding the peer to a room whose creation it was not sent here."""
        event = stored.event
        if event.get("type") != ROOM_SCOPE or event.get("room") in self.sent_creates:
            return False
        return replay.adds(event, self.peer, self.store, self.mesh.trust, self.node.name)

    async def _replay_room(self, scope: Any) -> bool:
        """``resync`` ``scope_added``, then the room's events up to ``scope``; ``False`` once
        closed. Every event sent before is acknowledged first, so positions rise in the
        new pass and the acks stay in order."""
        while self.unacked and not self.closed:
            self.acked.clear()
            await self.acked.wait()
        if self.closed:
            return False
        self.write({"frame": "resync", "reason": "scope_added"})
        for stored in self.store.room_log(scope.event["room"], scope.position):
            if not self._should_send(stored):
                continue
            if not await self._await_window():
                return False
            await self._send_event(stored)
        return True

    def _should_send(self, stored: Any) -> bool:
        """A peer the trust list still holds, not an event that arrived over this connection,
        and one the peer's scope holds."""
        trust = self.mesh.trust  # read again if the file changed: may close this link
        if self.closed or trust.node_of(self.peer_der) != self.peer:
            return False
        if stored.event["id"] in self.arrived:
            return False
        return checks.wants(stored.event, self.peer, self.store, trust, self.node.name)

    async def _await_window(self) -> bool:
        """Wait until fewer than ``MAX_UNACKED`` events are unacked; ``False`` once closed."""
        while len(self.unacked) >= MAX_UNACKED and not self.closed:
            self.acked.clear()
            await self.acked.wait()
        return not self.closed

    async def _send_event(self, stored: Any) -> None:
        if stored.event.get("type") == ROOM_CREATE:
            self.sent_creates.add(stored.event["id"])
        self.write({"frame": "event", "position": stored.position, "event": stored.event})
        self.unacked.append(stored.position)
        await self.writer.drain()  # waits only while the buffer is over its high-water mark
