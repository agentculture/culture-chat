"""One live link to a neighbour, after the TLS handshake and the ``hello`` exchange.

Two tasks share the connection. The reader answers frames as they come and
never waits on the writer, so a full send buffer cannot stop acks from being
read. The sender streams this node's log to the neighbour: on ``resume`` it
replays from the event after the neighbour's cursor (or the whole log, after
``resync``) up to the last position at that moment, sends ``caught_up``, and
then follows the log live. Because every event is sent from the durable log,
nothing is sent before it is stored, and replay and live events are one path.
"""

from __future__ import annotations

import asyncio
import collections
import itertools
import logging
from typing import TYPE_CHECKING, Any

from culture_chat.federation import checks
from culture_chat.protocol.contract import problems
from culture_chat.protocol.framing import FrameError, decode, encode
from culture_chat.store import Cursor, parse_id

if TYPE_CHECKING:
    from culture_chat.federation.mesh import Mesh

log = logging.getLogger(__name__)

MAX_UNACKED = 1024
PING_EVERY = 15.0
SILENT_FOR = 45.0
_DRAIN_EVERY = 64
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
    ):
        self.mesh, self.peer = mesh, peer
        self.node, self.store = mesh.node, mesh.node.store
        self.reader, self.writer = reader, writer
        self.dialled_by, self.peer_epoch = dialled_by, peer_epoch
        self.wake = asyncio.Event()
        self.acked = asyncio.Event()
        self.unacked: collections.deque[int] = collections.deque()
        self.caught_up = False  # the neighbour finished its replay to us
        # ids that arrived over this connection, so they are not sent back over it; a new
        # connection starts empty, so a restored neighbour gets its own lost events back
        self.arrived: collections.OrderedDict[str, None] = collections.OrderedDict()
        self.closed = False
        self.done = asyncio.Event()
        self._tasks: list[asyncio.Task] = []

    # -- writing ----------------------------------------------------------------

    def write(self, frame: dict[str, Any]) -> None:
        if not self.writer.is_closing():
            self.writer.write(encode(frame))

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
        cursor = self.store.cursor(self.peer)
        resume: dict[str, Any] = {"frame": "resume"}
        if cursor is not None:
            resume["after"] = {"position": cursor.position, "id": cursor.event_id}
        self.write(resume)
        self._tasks.append(asyncio.create_task(self._ping()))
        try:
            while not self.closed:
                try:
                    line = await asyncio.wait_for(self.reader.readline(), SILENT_FOR)
                except TimeoutError:
                    self.close("protocol_error", "no frame for 45 seconds")
                    break
                except ValueError:
                    self.close("protocol_error", "a frame is longer than 1 MiB")
                    break
                if not line:
                    break
                try:
                    frame = decode(line)
                except FrameError as err:
                    self.close("protocol_error", err.detail)
                    break
                self._on_frame(frame)
        except OSError:  # includes ConnectionError
            pass
        finally:
            for task in self._tasks:
                task.cancel()
            self.close()
            self.done.set()
            self.mesh.dropped(self)

    def _on_frame(self, frame: dict[str, Any]) -> None:
        kind = frame.get("frame")
        if kind == "event":
            self._on_event(frame)
        elif kind == "ack":
            self._on_ack(frame)
        elif kind == "resume":
            self._on_resume(frame)
        elif kind == "caught_up":
            self.caught_up = True
            self.mesh.changed()
        elif kind == "ping":
            self._on_ping(frame)
        elif kind == "refuse":
            log.info("%s refused %s: %s", self.peer, frame.get("id"), frame.get("code"))
        elif kind == "bye":
            self.close()
        elif kind not in ("pong", "resync"):
            self.close("protocol_error", f"a link does not carry {kind!r} frames")

    def _on_ack(self, frame: dict[str, Any]) -> None:
        position = frame.get("position")
        if isinstance(position, int):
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
        position, event = frame.get("position"), frame.get("event")
        if not isinstance(position, int) or isinstance(position, bool) or position < 1:
            self.close("protocol_error", "an event frame needs a position")
            return
        cursor = self._event_cursor(position, event)
        try:
            verdict = checks.check(
                event, self.store, self.mesh.trust, self.node.name, self.node.key
            )
        except checks.Refused as refused:
            self._answer_refused(position, event, cursor, refused)
        else:
            self._store_event(event, verdict, cursor)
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
        while True:
            batch = list(itertools.islice(self.store.iter_log(after, upto), 256))
            if not batch:
                return
            for stored in batch:
                after = stored.position
                if not self._should_send(stored):
                    continue
                if not await self._await_window():
                    return
                await self._send_event(stored)
            await self.writer.drain()

    def _should_send(self, stored: Any) -> bool:
        """Not an event that arrived over this connection, and one the peer's scope holds."""
        if stored.event["id"] in self.arrived:
            return False
        return checks.wants(stored.event, self.peer, self.store, self.mesh.trust, self.node.name)

    async def _await_window(self) -> bool:
        """Wait until fewer than ``MAX_UNACKED`` events are unacked; ``False`` once closed."""
        while len(self.unacked) >= MAX_UNACKED and not self.closed:
            self.acked.clear()
            await self.acked.wait()
        return not self.closed

    async def _send_event(self, stored: Any) -> None:
        self.write({"frame": "event", "position": stored.position, "event": stored.event})
        self.unacked.append(stored.position)
        if len(self.unacked) % _DRAIN_EVERY == 0:
            await self.writer.drain()

    async def _ping(self) -> None:
        for nonce in itertools.count():
            await asyncio.sleep(PING_EVERY)
            self.write({"frame": "ping", "nonce": nonce % 4294967296})
