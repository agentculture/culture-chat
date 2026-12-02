"""One live link to a neighbour, after the TLS handshake and the ``hello`` exchange.

Two tasks share the connection. The reader answers frames as they come and
never waits on the writer, so a full send buffer cannot stop acks from being
read. The sender streams this node's log to the neighbour: on ``resume`` it
replays from the event after the neighbour's cursor (or the whole log, after
``resync``) up to the last position at that moment, sends ``caught_up``, and
then follows the log live. Because every event is sent from the durable log,
nothing is sent before it is stored, and replay and live events are one path.

A ``room.scope`` that adds the neighbour to a room whose creation it was not sent on this
connection starts a replay of that room (design record Decision 7, ``replay.py``): the
sender waits until every event sent is acknowledged, sends ``resync`` ``scope_added`` and
the room's events from its log up to that ``room.scope``, then carries on. A receiver in
such a pass keeps aside what it cannot judge before the ``room.scope`` admits it.
"""

from __future__ import annotations

import asyncio
import collections
import itertools
import logging
from typing import TYPE_CHECKING, Any

from culture_chat.federation import checks, replay
from culture_chat.protocol.contract import problems, validator
from culture_chat.protocol.framing import MAX_LINE, FrameError, decode, encode
from culture_chat.store import Cursor, parse_id

if TYPE_CHECKING:
    from culture_chat.federation.mesh import Mesh

log = logging.getLogger(__name__)

MAX_UNACKED = 1024
PING_EVERY = 15.0
SILENT_FOR = 45.0
#: Bytes waiting in the transport's write buffer past which the link is closed: the
#: neighbour has stopped reading (acks, refuses and pongs are written without a drain).
MAX_WRITE_BUFFER = 4 * MAX_LINE
_ARRIVED_KEEP = 65536


class Link:
    def __init__(
        self,
        mesh: Mesh,
        peer: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        dialled_by: str,
        peer_epoch: str,
        peer_der: bytes | None,
    ):
        self.mesh, self.peer = mesh, peer
        self.node, self.store = mesh.node, mesh.node.store
        self.reader, self.writer = reader, writer
        self.dialled_by, self.peer_epoch = dialled_by, peer_epoch
        self.peer_der = peer_der  # the certificate the peer presented, checked at each use
        self.wake = asyncio.Event()
        self.acked = asyncio.Event()
        self.unacked: collections.deque[int] = collections.deque()
        self.caught_up = False  # the neighbour finished its replay to us
        self.scope_pass = False  # the neighbour replays a room this node was added to
        self.sent_creates: set[str] = set()  # rooms whose room.create went over this link
        self.scope_announced = False  # this side sent resync scope_added on this link
        # ids that arrived over this connection, so they are not sent back over it; a new
        # connection starts empty, so a restored neighbour gets its own lost events back
        self.arrived: collections.OrderedDict[str, None] = collections.OrderedDict()
        self.closed = False
        self.done = asyncio.Event()
        self._tasks: list[asyncio.Task] = []

    # -- writing ----------------------------------------------------------------

    def write(self, frame: dict[str, Any]) -> None:
        if self.writer.is_closing():
            return
        self.writer.write(encode(frame))
        if self.writer.transport.get_write_buffer_size() > MAX_WRITE_BUFFER:
            log.warning("closed the link to %s: it does not read what is sent", self.peer)
            self.closed = True  # no bye: it would wait behind the same full buffer
            self.writer.transport.abort()

    def close(self, reason: str | None = None, detail: str = "") -> None:
        """Send ``bye`` (when a reason is given) and close the connection."""
        if self.closed:
            return
        self.closed = True
        if reason:
            frame = {"frame": "bye", "reason": reason}
            if detail:
                frame["detail"] = detail[:300]
            self.write(frame)
        self.writer.close()

    # -- the reader ---------------------------------------------------------------

    async def run(self) -> None:
        """Read frames until the link ends; the caller has registered the link."""
        cursor = self.mesh.resume_point(self.peer)
        resume: dict[str, Any] = {"frame": "resume"}
        if cursor is not None:
            resume["after"] = {"position": cursor.position, "id": cursor.event_id}
        self.write(resume)
        self._tasks.append(asyncio.create_task(self._ping()))
        try:
            await self._read_frames()
        except OSError:  # includes ConnectionError
            pass
        except Exception:  # a frame this code did not expect must not end the node's links
            log.exception("the link to %s failed", self.peer)
            self.close("protocol_error", "the frame could not be processed")
        finally:
            for task in self._tasks:
                task.cancel()
            self.close()
            self.done.set()
            self.mesh.dropped(self)

    async def _read_frames(self) -> None:
        while not self.closed:
            try:
                line = await asyncio.wait_for(self.reader.readline(), SILENT_FOR)
            except TimeoutError:
                self.close("protocol_error", "no frame for 45 seconds")
                return
            except ValueError:
                self.close("protocol_error", "a frame is longer than 1 MiB")
                return
            if not line:
                return
            try:
                frame = decode(line)
            except FrameError as err:
                self.close("protocol_error", err.detail)
                return
            self._on_frame(frame)

    def _on_frame(self, frame: dict[str, Any]) -> None:
        kind = frame.get("frame")
        handler = LINK_FRAMES.get(kind) if isinstance(kind, str) else None
        if handler is None:
            self.close("protocol_error", f"a link does not carry {kind!r} frames")
        else:
            getattr(self, handler)(frame)

    def _on_caught_up(self, frame: dict[str, Any]) -> None:
        self.caught_up = True
        self.mesh.changed()

    def _on_refuse(self, frame: dict[str, Any]) -> None:
        log.info("%s refused %s: %s", self.peer, frame.get("id"), frame.get("code"))

    def _on_bye(self, frame: dict[str, Any]) -> None:
        self.close()

    def _ignore(self, frame: dict[str, Any]) -> None:
        """``pong``: any frame keeps the link alive."""

    def _on_resync(self, frame: dict[str, Any]) -> None:
        """The sender starts a new pass; ``scope_added`` says a room this node was added to
        follows, so what only its admission can settle is kept aside (``replay.py``)."""
        if frame.get("reason") == "scope_added":
            self.scope_pass = True

    def _on_ack(self, frame: dict[str, Any]) -> None:
        if problems("link.json#/$defs/ack", frame):
            self.close("protocol_error", "an ack needs a position")
            return
        position = frame["position"]
        while self.unacked and self.unacked[0] <= position:
            self.unacked.popleft()
        self.acked.set()

    def _on_resume(self, frame: dict[str, Any]) -> None:
        if problems("link.json#/$defs/resume", frame) or self._has_sender():
            self.close("protocol_error", "one valid resume per link")
            return
        self._tasks.append(asyncio.create_task(self._send(frame), name="sender"))

    def _on_ping(self, frame: dict[str, Any]) -> None:
        if not problems("link.json#/$defs/ping", frame):
            self.write({"frame": "pong", "nonce": frame["nonce"]})

    def _has_sender(self) -> bool:
        return any(t.get_name() == "sender" for t in self._tasks)

    def _on_event(self, frame: dict[str, Any]) -> None:
        wrong = _frame_problem(frame)
        if wrong:
            self.close("protocol_error", f"not an event frame: {wrong}")
            return
        trust = self.mesh.trust  # read again if the file changed: may close this link
        if self.closed:
            return
        position, event = frame["position"], frame["event"]
        cursor = self._event_cursor(position, event)
        try:
            verdict = checks.check(
                event, self.store, trust, self.node.name, self.node.key, via=self.peer
            )
        except checks.Refused as refused:
            room = None
            if self.scope_pass:
                room = replay.keepable(self.store, event, refused, trust, self.node.name)
            if room is None:
                self._answer_refused(position, event, cursor, refused)
            else:  # kept aside, unstored, until a room.scope admits this node
                self.store.hold(event, room, self.peer, cursor)
                if event.get("type") == "room.scope":
                    self.mesh.admit(room)
        else:
            self._store_event(event, verdict, cursor)
            if verdict is None and event.get("type") == "room.scope":
                self.mesh.admit(event["room"])
        self.write({"frame": "ack", "position": position})

    def _event_cursor(self, position: int, event: Any) -> Cursor | None:
        """The cursor to move past this event, or ``None`` when it has no usable id."""
        if not isinstance(event, dict):
            return None
        try:
            parse_id(event.get("id"))
        except ValueError:
            return None
        return Cursor(self.peer, position, event["id"])

    def _answer_refused(
        self, position: int, event: Any, cursor: Cursor | None, refused: checks.Refused
    ) -> None:
        self.mesh.refuse(self.peer, refused.code, event, refused.detail)
        if refused.code == "unknown_origin" and cursor is not None:
            origin = parse_id(cursor.event_id).node
            self.mesh.note_unknown_origin(self.peer, origin, self.store.cursor(self.peer))
        if refused.code == "conflict":
            self.node.commit(event, cursor=cursor)  # keeps the first; the store audits it
        elif cursor is not None:
            self.store.set_cursor(cursor)
        answer: dict[str, Any] = {"frame": "refuse", "position": position}
        answer["code"] = refused.code
        if cursor is not None:
            answer["id"] = cursor.event_id
        if refused.detail:
            answer["detail"] = refused.detail
        self.write(answer)

    def _store_event(
        self, event: dict[str, Any], verdict: str | None, cursor: Cursor | None
    ) -> None:
        if verdict != checks.DUPLICATE:
            self.arrived[event["id"]] = None
            if len(self.arrived) > _ARRIVED_KEEP:
                self.arrived.popitem(last=False)
        result = self.node.commit(event, cursor=cursor)
        if result.skewed:
            self.mesh.audit.skewed += 1

    # -- the sender ---------------------------------------------------------------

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
                if not self._should_send(stored):
                    continue
                if self._adds_peer(stored):
                    if not await self._replay_room(stored):
                        return
                    continue
                if not await self._await_window():
                    return
                self._announce(stored)
                await self._send_event(stored)
            await self.writer.drain()

    def _announce(self, stored: Any) -> None:
        """``resync`` ``scope_added`` before the first creation the peer is not in (positions
        keep rising), so it keeps that room aside until a ``room.scope`` admits it."""
        if not self.scope_announced and replay.leaves_out(
            stored.event, self.peer, self.mesh.trust, self.node.name
        ):
            self.write({"frame": "resync", "reason": "scope_added"})
            self.scope_announced = True

    def _adds_peer(self, stored: Any) -> bool:
        """A ``room.scope`` adding the peer to a room whose creation it was not sent here."""
        event = stored.event
        if event.get("type") != "room.scope" or event.get("room") in self.sent_creates:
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
        self.scope_announced = True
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
        if stored.event.get("type") == "room.create":
            self.sent_creates.add(stored.event["id"])
        self.write({"frame": "event", "position": stored.position, "event": stored.event})
        self.unacked.append(stored.position)
        await self.writer.drain()  # waits only while the buffer is over its high-water mark

    async def _ping(self) -> None:
        for nonce in itertools.count():
            await asyncio.sleep(PING_EVERY)
            self.write({"frame": "ping", "nonce": nonce % 4294967296})


#: Every frame of ``contract/link.json`` and the :class:`Link` method that takes it from a
#: neighbour. ``hello`` is only the first frame, read before the link exists (``mesh.py``);
#: it, a frame without an entry and an unknown one close the link with ``protocol_error``.
LINK_FRAMES: dict[str, str | None] = {
    "hello": None,
    "resume": "_on_resume",
    "resync": "_on_resync",
    "event": "_on_event",
    "caught_up": "_on_caught_up",
    "ack": "_on_ack",
    "refuse": "_on_refuse",
    "ping": "_on_ping",
    "pong": "_ignore",
    "bye": "_on_bye",
}


def _frame_problem(frame: dict[str, Any]) -> str | None:
    """Why an event frame breaks ``link.json``, outside its ``event``; ``None`` when it does not.

    The event itself is judged by :func:`checks.check`, so a bad event is refused
    (``invalid``) and the link stays up; a bad frame around it is a protocol error.
    """
    for err in validator("link.json#/$defs/event").errors(frame):
        if err.path[:1] != ("event",):
            return f"{err.keyword} at {list(err.path)}: {err.message}"[:200]
    return None
