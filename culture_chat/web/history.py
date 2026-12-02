"""A room's messages for a page: read from the node, as the person, when the page is asked for.

The node has no query for a room's messages; its ``subscribe`` replays a room's log from a
position. The person's own node session already follows every room live for the event streams,
so a page reads history on a second, short-lived session for the same person
(``People.reader``): ``subscribe`` to the one room after a position, collect until the node says
``caught_up``, close. The node applies the person's grants and membership to the replay exactly
as to live delivery, so a page shows nothing the person may not see. A room not joined is
``not_member``.

Memory stays bounded: a page keeps at most :data:`LIMIT` events (the latest), plus a count of
replies per thread and the room's context (below). The replay itself reads the room's whole log,
so the time a page takes grows with the room's history (no measurement of a large room was made).

A room's compactions (design record Decision 11): every page's history also keeps the room's
context and its load (``culture_chat.compact.load``, the definition the compact program uses),
which also says which messages each compaction's stretch holds: every top-level message whose
place in display order is from the compaction's ``first`` to its ``last``, decided from the
messages' own places (:meth:`~culture_chat.compact.load.Context.owner`). The room's page shows
a compaction as a marker where its stretch was, with only its count and its compressed text: the
messages of its stretch that the page holds are not shown in the log, and every original is read
by the compaction's own page (:func:`read_stretch`), one compaction and :data:`PAGE` messages at
a time. A compaction whose bounds the node does not hold (yet) takes nothing: the room's page
shows every message and says so on the marker.
"""

from __future__ import annotations

import bisect
import collections
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from culture_chat.compact.load import COMPACTION, Context, in_room_conversation, order

#: The most events one page shows.
LIMIT = 200
#: The most original messages one compaction's page shows at a time.
PAGE = 100
POST = "message.post"
SHOWN = (POST, "run.notice", COMPACTION)
Event = dict[str, Any]


def thread_of(event: Event) -> str | None:
    return (event.get("data") or {}).get("thread")


def is_root(event: Event) -> bool:
    return event.get("type") == POST and thread_of(event) is None


def is_run(event: Event) -> bool:
    return event.get("type") == POST and "run" in (event.get("data") or {})


def is_marker(event: Event) -> bool:
    return event.get("type") == COMPACTION and thread_of(event) is None


def in_room(event: Event) -> bool:
    """What a room's page shows: its top-level messages and its compactions."""
    return is_root(event) or is_marker(event)


@dataclass(frozen=True)
class Marker:
    """What a collapsed marker needs: how many messages it stands for, and whether its stretch
    is known on this node (else it took nothing and the page says so)."""

    count: int
    resolved: bool


@dataclass
class History:
    room: str
    keep: Callable[[Event], bool]
    limit: int = LIMIT
    events: collections.deque = field(default_factory=collections.deque)
    replies: collections.Counter = field(default_factory=collections.Counter)
    closed: set[str] = field(default_factory=set)
    context: Context = field(default_factory=Context)

    def __post_init__(self) -> None:
        self.events = collections.deque(maxlen=self.limit)

    def add(self, event: Event, position: int = 0) -> None:
        etype = event.get("type")
        if etype == "thread.close":
            self.closed.add((event.get("data") or {}).get("thread", ""))
            return
        if etype not in SHOWN:
            return
        if in_room_conversation(event):
            self.context.add(event, position)
        thread = thread_of(event)
        if etype == POST and thread:
            self.replies[thread] += 1
        if self.keep(event):
            self.events.append(event)

    def marker(self, compaction: str) -> Marker:
        return Marker(self.context.owned(compaction), self.context.resolved(compaction))

    def shown(self) -> list[Event]:
        """The kept events in display order; a top-level message is left out when the stretch
        of a compaction shown here holds its place (its marker stands for it)."""
        markers = {e.get("id") for e in self.events if is_marker(e)}

        def hidden(event: Event) -> bool:
            return bool(markers) and is_root(event) and self.context.owner(order(event)) in markers

        return sorted((e for e in self.events if not hidden(e)), key=order)


# -- one compaction's page ----------------------------------------------------------------

_CURSOR = re.compile(
    r"^(\d{1,16})\.(\d{1,10})\.([A-Za-z0-9-]{1,64})\.([A-Za-z0-9]{1,40})\.(\d{1,19})$"
)


def cursor(place: tuple) -> str:
    """A place in display order as text for a link (the page after it)."""
    return ".".join(str(part) for part in place)


def parse_cursor(text: str) -> tuple | None:
    """The place a link's ``after`` names, or ``None`` when it names none."""
    found = _CURSOR.match(text or "")
    if found is None:
        return None
    wall, logical, node, epoch, seq = found.groups()
    return (int(wall), int(logical), node, epoch, int(seq))


@dataclass
class _Find:
    """The first pass: the compaction, and its stretch from the room's context."""

    compaction_id: str
    context: Context = field(default_factory=Context)
    compaction: Event | None = None

    def add(self, event: Event, position: int = 0) -> None:
        if in_room_conversation(event):
            self.context.add(event, position)
        if is_marker(event) and event.get("id") == self.compaction_id:
            self.compaction = event


@dataclass
class _Collect:
    """The second pass: the stretch's messages after ``after``, at most ``PAGE`` (and one more,
    to know whether a next page exists), and how many the stretch holds in all."""

    first: tuple
    last: tuple
    after: tuple | None
    count: int = 0
    held: list[tuple[tuple, Event]] = field(default_factory=list)

    def add(self, event: Event) -> None:
        if not is_root(event):
            return
        place = order(event)
        if not self.first <= place <= self.last:
            return
        self.count += 1
        if self.after is not None and place <= self.after:
            return
        bisect.insort(self.held, (place, event), key=lambda held: held[0])
        del self.held[PAGE + 1 :]


@dataclass
class Stretch:
    """One compaction for its own page: whether its stretch is known on this node, how many
    messages it holds, and one page of them in display order."""

    compaction: Event | None = None
    resolved: bool = False
    count: int = 0
    originals: list[Event] = field(default_factory=list)
    #: The ``after`` of the next page's link, when there is one.
    next_after: str | None = None
    first_page: bool = True


Sink = Callable[[Event, int], None]


async def _replay(people: Any, email: str, room: str, sink: Sink, after: int = 0) -> None:
    """Every event of ``room`` the person may see, after log position ``after``, to ``sink``
    with its position."""

    def on_event(frame: dict[str, Any]) -> None:
        event = frame.get("event") or {}
        if event.get("room") == room:
            position = frame.get("position")
            sink(event, position if isinstance(position, int) else 0)

    session = await people.reader(email, on_event)
    try:
        await session.subscribe([room], after=after)
    finally:
        await session.close()


async def read(people: Any, email: str, room: str, keep: Callable[[Event], bool]) -> History:
    """The room's events that ``keep`` picks, as the person may see them.

    Raises ``aio_client.NodeError``: ``not_member`` for a room not joined, else the node's code.
    """
    history = History(room, keep)
    await _replay(people, email, room, history.add)
    return history


async def read_stretch(
    people: Any, email: str, room: str, compaction: str, after: tuple | None = None
) -> Stretch:
    """A compaction of the room and one page of its original messages (those after ``after``),
    as the person may see them: two replays, the first to find the compaction and its stretch,
    the second (from the stretch's first position, when known) to collect the page."""
    found = _Find(compaction)
    await _replay(people, email, room, found.add)
    shown = Stretch(found.compaction, first_page=after is None)
    span = found.context.span(compaction)
    if found.compaction is None or span is None:
        return shown
    collect = _Collect(span[0], span[1], after)
    start = found.context.starts.get(compaction, 0)
    await _replay(people, email, room, lambda event, _: collect.add(event), max(0, start - 1))
    shown.resolved, shown.count = True, collect.count
    shown.originals = [event for _, event in collect.held[:PAGE]]
    if len(collect.held) > PAGE:
        shown.next_after = cursor(collect.held[PAGE - 1][0])
    return shown


def in_thread(root: str) -> Callable[[Event], bool]:
    return lambda event: event.get("id") == root or thread_of(event) == root
