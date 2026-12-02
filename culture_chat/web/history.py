"""A room's messages for a page: read from the node, as the person, when the page is asked for.

The node has no query for a room's messages; its ``subscribe`` replays a room's log from a
position. The person's own node session already follows every room live for the event streams,
so a page reads history on a second, short-lived session for the same person
(``People.reader``): ``subscribe`` to the one room after position 0, collect until the node says
``caught_up``, close. The node applies the person's grants and membership to the replay exactly
as to live delivery, so a page shows nothing the person may not see. A room not joined is
``not_member``.

Memory stays bounded: a page keeps at most :data:`LIMIT` events (the latest), plus a count of
replies per thread. The replay itself reads the room's whole log, so the time a page takes grows
with the room's history (no measurement of a large room was made).

A room's compactions (design record Decision 11): every page's history also keeps the room's
context and its load (``culture_chat.compact.load``, the definition the compact program uses).
When the page keeps a compaction, the room's messages it held up to the compaction's ``last``
message leave the log and go with the compaction, whose marker shows them (:attr:`History.
originals`): the marker stands in the conversation where the stretch was.
"""

from __future__ import annotations

import collections
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from culture_chat.compact.load import COMPACTION, Context, in_room_conversation, order

#: The most events one page shows.
LIMIT = 200
POST = "message.post"
SHOWN = (POST, "run.notice", COMPACTION)
Event = dict[str, Any]


def thread_of(event: Event) -> str | None:
    return (event.get("data") or {}).get("thread")


def is_root(event: Event) -> bool:
    return event.get("type") == POST and thread_of(event) is None


def is_run(event: Event) -> bool:
    return event.get("type") == POST and "run" in (event.get("data") or {})


def in_room(event: Event) -> bool:
    """What a room's page shows: its top-level messages and its compactions."""
    return is_root(event) or (event.get("type") == COMPACTION and thread_of(event) is None)


@dataclass
class History:
    room: str
    keep: Callable[[Event], bool]
    limit: int = LIMIT
    events: collections.deque = field(default_factory=collections.deque)
    replies: collections.Counter = field(default_factory=collections.Counter)
    closed: set[str] = field(default_factory=set)
    context: Context = field(default_factory=Context)
    #: The messages each kept compaction took out of the log, by its id.
    originals: dict[str, list[Event]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.events = collections.deque(maxlen=self.limit)

    def add(self, event: Event) -> None:
        etype = event.get("type")
        if etype == "thread.close":
            self.closed.add((event.get("data") or {}).get("thread", ""))
            return
        if etype not in SHOWN:
            return
        if in_room_conversation(event):
            self.context.add(event)
        thread = thread_of(event)
        if etype == POST and thread:
            self.replies[thread] += 1
        if not self.keep(event):
            return
        if etype == COMPACTION and thread is None:
            self._stretch_out(event)
        self.events.append(event)

    def _stretch_out(self, compaction: Event) -> None:
        """Move the room's messages up to the compaction's last one out of the log, to it."""
        last = (compaction.get("data") or {}).get("last")
        until = next((order(e) for e in self.events if e.get("id") == last), order(compaction))
        moved = [e for e in self.events if is_root(e) and order(e) <= until]
        self.originals[compaction["id"]] = sorted(moved, key=order)
        kept = [e for e in self.events if not (is_root(e) and order(e) <= until)]
        self.events.clear()
        self.events.extend(kept)

    def shown(self) -> list[Event]:
        return sorted(self.events, key=order)


#: The most messages a compaction's page holds while it looks for the compaction.
STRETCH = 2000


@dataclass
class Stretch:
    """One compaction and the original messages of its stretch, for the compaction's own page:
    the room's top-level messages from its ``first`` to its ``last`` in display order, of the
    latest :data:`STRETCH` the reader held when the compaction came."""

    compaction_id: str
    held: collections.deque = field(default_factory=lambda: collections.deque(maxlen=STRETCH))
    compaction: Event | None = None
    originals: list[Event] = field(default_factory=list)

    def add(self, event: Event) -> None:
        if self.compaction is not None:
            return
        if is_root(event):
            self.held.append(event)
        elif event.get("type") == COMPACTION and event.get("id") == self.compaction_id:
            data = event.get("data") or {}
            orders = {e.get("id"): order(e) for e in self.held}
            first = orders.get(data.get("first"), (0,))
            last = orders.get(data.get("last"), order(event))
            self.originals = sorted((e for e in self.held if first <= order(e) <= last), key=order)
            self.compaction = event
            self.held.clear()


async def _replay(people: Any, email: str, room: str, sink: Any) -> None:
    def on_event(frame: dict[str, Any]) -> None:
        event = frame.get("event") or {}
        if event.get("room") == room:
            sink.add(event)

    session = await people.reader(email, on_event)
    try:
        await session.subscribe([room], after=0)
    finally:
        await session.close()


async def read(people: Any, email: str, room: str, keep: Callable[[Event], bool]) -> History:
    """The room's events that ``keep`` picks, as the person may see them.

    Raises ``aio_client.NodeError``: ``not_member`` for a room not joined, else the node's code.
    """
    history = History(room, keep)
    await _replay(people, email, room, history)
    return history


async def read_stretch(people: Any, email: str, room: str, compaction: str) -> Stretch:
    """A compaction of the room and its original messages, as the person may see them."""
    stretch = Stretch(compaction)
    await _replay(people, email, room, stretch)
    return stretch


def in_thread(root: str) -> Callable[[Event], bool]:
    return lambda event: event.get("id") == root or thread_of(event) == root
