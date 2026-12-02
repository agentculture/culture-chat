"""The new messages of the rooms the account may read, read from the node a pass at a time.

Each pass opens a session at client protocol 2 as the embed account, asks the node which rooms
it may read (the ``rooms`` query: exactly the rooms its ``embed`` mark names), and replays each
room after the last position read from it. The node decides what the account sees; this module
never names a room itself.

A replay is read as a stream (:meth:`_Reader.replay`), frame by frame, never held whole: at most
``room`` messages are taken per pass (the caller's free room in its queue), and a room cut short
is read on, the next pass, from the last event read, so nothing is skipped and nothing is read
twice. The node has :data:`NODE_SECONDS` for each :data:`BATCH` events of a replay (a deadline
per batch of progress, not per replay), so a long replay is never cut only for being long. One
room that fails (a refusal, a timeout, a broken session) is logged and left for the next pass;
the rooms after it are still read.

Positions are kept by ``positions.Positions`` (a small file in the state directory), so a
restart reads on from where the last run was.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from culture_chat.client import ChatError, NodeUnavailable
from culture_chat.embed.positions import Positions
from culture_chat.query_client import QueryClient

POST = "message.post"
#: Seconds the node has for the hello, the rooms query and each :data:`BATCH` events of a replay.
NODE_SECONDS = 30.0
BATCH = 500
#: How often a replay in progress looks at the program's stop, in seconds.
STOP_SECONDS = 0.25


@dataclass(frozen=True)
class Message:
    id: str
    room: str
    text: str = field(repr=False)  # never printed: it goes to the gateway and nowhere else
    position: int = 0  # the node's log position of the message


class _Reader(QueryClient):
    """A session that reads a replay as the node streams it."""

    def replay(
        self, room: str, after: int, seconds: float, stop: threading.Event | None = None
    ) -> Iterator[dict[str, Any]]:
        """The event frames of ``room`` after ``after``, then the ``caught_up`` frame; it ends
        early, without ``caught_up``, within :data:`STOP_SECONDS` of ``stop`` being set.

        Raises ``TimeoutError`` when :data:`BATCH` events (or the end) do not come within
        ``seconds``, ``ChatError`` on the node's refusal, ``NodeUnavailable`` on a lost session.
        """
        self._write({"frame": "subscribe", "after": after, "rooms": [room]})
        deadline, count = time.monotonic() + seconds, 0
        while True:
            frame = self._next(deadline, stop)
            if frame is None:
                return
            kind = frame.get("frame")
            if kind == "error":
                raise ChatError(frame.get("code", "invalid"), frame.get("detail", ""))
            if kind not in ("event", "caught_up"):
                continue
            yield frame
            if kind == "caught_up":
                return
            count += 1
            if count % BATCH == 0:
                deadline = time.monotonic() + seconds

    def _next(self, deadline: float, stop: threading.Event | None) -> dict[str, Any] | None:
        """The next frame by ``deadline``; ``None`` once ``stop`` is set (looked at every
        :data:`STOP_SECONDS`; a frame partly read stays in the buffer)."""
        while True:
            if stop is not None and stop.is_set():
                return None
            try:
                return self._read(min(deadline, time.monotonic() + STOP_SECONDS))
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise


class Follower:
    def __init__(
        self,
        socket: Path,
        account: str,
        credential: str,
        positions: Positions | None = None,
        log: Callable[[str], None] | None = None,
        stop: threading.Event | None = None,
    ):
        self._socket, self._account, self._credential = socket, account, credential
        self._stop = stop
        self._log = log or (lambda _line: None)
        #: Each room's last position read; the same dict as ``positions.rooms``.
        self.positions: dict[str, int] = (positions or Positions(None)).rooms
        self.failed_rooms: dict[str, str] = {}  # room -> why, for the last pass

    def read(self, room: int) -> list[Message]:
        """Up to ``room`` new messages of the named rooms. Raises the client's errors
        (``NodeUnavailable``, ``ChatError``, ``TimeoutError``) when the node cannot be read at
        all; a failure of one room's replay leaves that room for the next pass."""
        found: list[Message] = []
        before, self.failed_rooms = self.failed_rooms, {}
        client = self._connect()
        try:
            for named in client.rooms():
                if len(found) >= room or (self._stop is not None and self._stop.is_set()):
                    break
                client = self._read_one(client, named["id"], found, room, before)
        finally:
            client.close()
        return found

    def _connect(self) -> _Reader:
        return _Reader.connect(
            self._account, self._credential, socket_path=self._socket, timeout=NODE_SECONDS
        )

    def _read_one(
        self, client: _Reader, room_id: str, found: list[Message], room: int, before: dict
    ) -> _Reader:
        """Read one room; the session to go on with (a new one when this room broke it)."""
        try:
            if self._read_room(client, room_id, found, room):
                return client
        except (ChatError, TimeoutError, NodeUnavailable) as err:
            if room_id not in before:  # said once while it lasts, not every pass
                self._log(f"room {room_id} could not be read this pass: {type(err).__name__}")
            self.failed_rooms[room_id] = type(err).__name__
        client.close()  # its subscription may still be streaming: start afresh
        return self._connect() if len(found) < room else client

    def _read_room(self, client: _Reader, room_id: str, found: list[Message], room: int) -> bool:
        """Whether the replay was read to ``caught_up`` (else it was cut for room, or stopped)."""
        after = self.positions.get(room_id, 0)
        for frame in client.replay(room_id, after, NODE_SECONDS, self._stop):
            if frame.get("frame") == "caught_up":
                head = frame.get("position")
                self.positions[room_id] = max(after, head if isinstance(head, int) else 0)
                return True
            position, event = frame.get("position"), frame.get("event")
            if not isinstance(position, int) or not isinstance(event, dict) or position <= after:
                continue
            if len(found) >= room:
                return False  # read on from the last event taken
            after = self.positions[room_id] = position
            message = _message(event, room_id, position)
            if message is not None:
                found.append(message)
        return False


def _message(event: dict[str, Any], room_id: str, position: int) -> Message | None:
    data, event_id = event.get("data"), event.get("id")
    text = data.get("text") if isinstance(data, dict) else None
    if event.get("type") != POST or not isinstance(event_id, str):
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    return Message(event_id, room_id, text, position)
