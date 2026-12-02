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
"""

from __future__ import annotations

import collections
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

#: The most events one page shows.
LIMIT = 200
SHOWN = ("message.post", "run.notice")
Event = dict[str, Any]


def thread_of(event: Event) -> str | None:
    return (event.get("data") or {}).get("thread")


def is_root(event: Event) -> bool:
    return event.get("type") == "message.post" and thread_of(event) is None


def is_run(event: Event) -> bool:
    return event.get("type") == "message.post" and "run" in (event.get("data") or {})


def order(event: Event) -> tuple:
    """The display order: (wall_ms, logical, origin node, epoch, seq)."""
    hlc = event.get("hlc") or {}
    node, _, rest = str(event.get("id", "")).partition(".")
    epoch, _, seq = rest.partition(".")
    return (hlc.get("wall_ms", 0), hlc.get("logical", 0), node, epoch, int(seq or 0))


@dataclass
class History:
    room: str
    keep: Callable[[Event], bool]
    limit: int = LIMIT
    events: collections.deque = field(default_factory=collections.deque)
    replies: collections.Counter = field(default_factory=collections.Counter)
    closed: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.events = collections.deque(maxlen=self.limit)

    def add(self, event: Event) -> None:
        etype = event.get("type")
        if etype == "thread.close":
            self.closed.add((event.get("data") or {}).get("thread", ""))
            return
        if etype not in SHOWN:
            return
        thread = thread_of(event)
        if etype == "message.post" and thread:
            self.replies[thread] += 1
        if self.keep(event):
            self.events.append(event)

    def shown(self) -> list[Event]:
        return sorted(self.events, key=order)


async def read(people: Any, email: str, room: str, keep: Callable[[Event], bool]) -> History:
    """The room's events that ``keep`` picks, as the person may see them.

    Raises ``aio_client.NodeError``: ``not_member`` for a room not joined, else the node's code.
    """
    history = History(room, keep)

    def on_event(frame: dict[str, Any]) -> None:
        event = frame.get("event") or {}
        if event.get("room") == room:
            history.add(event)

    session = await people.reader(email, on_event)
    try:
        await session.subscribe([room], after=0)
    finally:
        await session.close()
    return history


def in_thread(root: str) -> Callable[[Event], bool]:
    return lambda event: event.get("id") == root or thread_of(event) == root
