"""A room's context and its load: the one definition the compact program and the page share.

Design record Decision 11 (culture-agents ``docs/d3/part-two-design.md``): **the context of a
conversation** is its compactions followed by the messages after the last one; **the load** is
the number of messages in that context, and an estimate of their size, against a budget set per
room. This module reads a room's events (in log order, as a replay gives them) and keeps:

- the room's compactions (``room.compaction`` without ``thread``), in the order they came;
- the room's own messages after them: each top-level ``message.post`` (a run's post included;
  thread replies are a thread's conversation, not the room's) that no compaction took.

**What a compaction takes** is decided from the messages' own places in display order, never
from the compaction's place: its stretch is every top-level message whose place is from its
``first`` message to its ``last``, both included. The bounds are read from the messages this
reader holds (every message not yet compacted is in :attr:`Context.tail`, so finding them costs
nothing beyond the load already kept). While this reader does not hold ``first`` or ``last`` (a
compaction that arrived from another node before one of its messages, a bound that is a thread
reply, or one that is not a message of this room), the compaction takes nothing: it is
**unresolved** (:meth:`Context.resolved`), and it is resolved the moment both bounds are held.

**A late message** (one that reaches this reader after its compaction was resolved, with a place
inside that stretch, from another node) was not given to the model. It stays in the tail, so an
agent's context still holds it and the load counts it, but it is marked ``late`` and no stretch
ever takes it, since two stretches never overlap (the home node refuses a compaction that would
overlap another, ``server/rules.py``). The page shows it with the compaction it falls inside
(:meth:`Context.owner`); ``docs/compact.md`` says the same.

The size is counted in characters of text, the compactions' and the messages': an estimate, not
the model's tokens (no tokenizer is run here). Memory grows with the load itself: a compaction
frees what it covers. Pure: no I/O, no HTTP, so the web program imports it too.

What an agent's context needs later (spec claim c54): an agent is given the compactions of the
room in this order, then the messages after them, which :class:`Context` computes from the events
alone: each compaction names its ``first`` and ``last`` message, its model and its text.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Any

POST = "message.post"
COMPACTION = "room.compaction"
Event = dict[str, Any]


def order(event: Event) -> tuple:
    """The display order: (wall_ms, logical, origin node, epoch, seq), ``docs/protocol/v1.md``."""
    hlc = event.get("hlc") or {}
    node, _, rest = str(event.get("id", "")).partition(".")
    epoch, _, seq = rest.partition(".")
    return (hlc.get("wall_ms", 0), hlc.get("logical", 0), node, epoch, int(seq or 0))


def text_of(event: Event) -> str:
    text = (event.get("data") or {}).get("text")
    return text if isinstance(text, str) else ""


def in_room_conversation(event: Event) -> bool:
    """A top-level message or compaction of the room (not a thread's)."""
    data = event.get("data") or {}
    return event.get("type") in (POST, COMPACTION) and "thread" not in data


@dataclass(frozen=True)
class Budget:
    """The most messages, and characters, a room's context should hold."""

    messages: int = 400
    chars: int = 120_000


@dataclass(frozen=True)
class Load:
    messages: int  # messages no compaction took (late ones included)
    chars: int  # their characters and the compactions' together
    compactions: int

    def over(self, budget: Budget) -> bool:
        return self.messages > budget.messages or self.chars > budget.chars

    def share(self, budget: Budget) -> float:
        """How full the context is, 0 to 1 (the fuller of the two measures)."""
        return min(1.0, max(self.messages / budget.messages, self.chars / budget.chars))


@dataclass(frozen=True)
class Entry:
    """One message no compaction took: no text, only what the load and a stretch need."""

    order: tuple
    id: str
    chars: int
    position: int = 0  # its position in the node's log, when the reader knows it
    late: bool = False  # its place is inside a stretch compacted before it came


@dataclass
class Context:
    compactions: list[Event] = field(default_factory=list)
    tail: list[Entry] = field(default_factory=list)
    #: How many messages each resolved compaction took out of the tail here, by its id.
    covered: dict[str, int] = field(default_factory=dict)
    #: How many late messages fell inside each compaction's stretch, by its id.
    late: dict[str, int] = field(default_factory=dict)
    #: The lowest log position of the messages each compaction took (0: not known).
    starts: dict[str, int] = field(default_factory=dict)
    _compacted_chars: int = 0
    _by_id: dict[str, Entry] = field(default_factory=dict)
    #: The resolved stretches, sorted by their first place: (first, last, compaction id).
    _spans: list[tuple[tuple, tuple, str]] = field(default_factory=list)
    _firsts: list[tuple] = field(default_factory=list)
    #: Unresolved compactions' (first, last) ids, and which compactions wait on an id.
    _pending: dict[str, tuple[str, str]] = field(default_factory=dict)
    _waiting: dict[str, set[str]] = field(default_factory=dict)

    def add(self, event: Event, position: int = 0) -> None:
        if not in_room_conversation(event) or not isinstance(event.get("id"), str):
            return
        if event.get("type") == POST:
            self._message(event, position)
        else:
            self._compaction(event)

    def _message(self, event: Event, position: int) -> None:
        if event["id"] in self._by_id:
            return
        place = order(event)
        owner = self.owner(place)
        entry = Entry(place, event["id"], len(text_of(event)), position, owner is not None)
        if owner is not None:
            self.late[owner] = self.late.get(owner, 0) + 1
        self.tail.append(entry)
        self._by_id[entry.id] = entry
        for compaction in sorted(self._waiting.pop(entry.id, ())):
            if compaction in self._pending:
                self._resolve(compaction)

    def _compaction(self, event: Event) -> None:
        data = event.get("data") or {}
        first, last = data.get("first"), data.get("last")
        self.compactions.append(event)
        self._compacted_chars += len(text_of(event))
        if isinstance(first, str) and isinstance(last, str):
            self._pending[event["id"]] = (first, last)
            self._resolve(event["id"])

    def _resolve(self, compaction: str) -> None:
        first_id, last_id = self._pending[compaction]
        first, last = self._by_id.get(first_id), self._by_id.get(last_id)
        if first is None or last is None:
            for wanted, held in ((first_id, first), (last_id, last)):
                if held is None:
                    self._waiting.setdefault(wanted, set()).add(compaction)
            return
        del self._pending[compaction]
        if first.order > last.order or first.late or last.late:
            return  # bounds out of order, or inside another stretch: it takes nothing, ever
        taken = [e for e in self.tail if first.order <= e.order <= last.order]
        self.covered[compaction] = len(taken)
        positions = [e.position for e in taken if e.position > 0]
        self.starts[compaction] = min(positions) if len(positions) == len(taken) else 0
        gone = {e.id for e in taken}
        self.tail = [e for e in self.tail if e.id not in gone]
        for entry_id in gone:
            del self._by_id[entry_id]
        at = bisect.bisect_left(self._firsts, first.order)
        self._firsts.insert(at, first.order)
        self._spans.insert(at, (first.order, last.order, compaction))

    def resolved(self, compaction: str) -> bool:
        """Whether the compaction's stretch is known here (both bounds held, in order)."""
        return compaction in self.covered

    def span(self, compaction: str) -> tuple[tuple, tuple] | None:
        """The first and last place of the compaction's stretch, when it is resolved."""
        found = next((s for s in self._spans if s[2] == compaction), None)
        return None if found is None else (found[0], found[1])

    def owner(self, place: tuple) -> str | None:
        """The resolved compaction whose stretch holds this place in display order, if any."""
        at = bisect.bisect_right(self._firsts, place) - 1
        if at < 0:
            return None
        first, last, compaction = self._spans[at]
        return compaction if first <= place <= last else None

    def owned(self, compaction: str) -> int:
        """The messages a compaction's marker stands for: those it took and the late ones."""
        return self.covered.get(compaction, 0) + self.late.get(compaction, 0)

    @property
    def load(self) -> Load:
        chars = self._compacted_chars + sum(e.chars for e in self.tail)
        return Load(len(self.tail), chars, len(self.compactions))

    def tail_over(self, budget: Budget) -> bool:
        """Whether the messages no compaction took alone pass the budget: what makes the
        program compact by itself (the compactions' own text never does, or each compaction
        would ask for the next)."""
        chars = sum(e.chars for e in self.tail)
        return len(self.tail) > budget.messages or chars > budget.chars

    def stretch(self, keep: int, most: int, most_chars: int) -> list[Entry]:
        """The oldest messages no compaction took, leaving the newest ``keep`` out, at most
        ``most`` of them and ``most_chars`` characters (always at least one when any is left).
        A late message is never taken (its place is inside a stretch already compacted)."""
        candidates = sorted((e for e in self.tail if not e.late), key=lambda e: e.order)
        candidates = candidates[: max(0, len(candidates) - keep)]
        taken: list[Entry] = []
        chars = 0
        for entry in candidates:
            if taken and (len(taken) >= most or chars + entry.chars > most_chars):
                break
            taken.append(entry)
            chars += entry.chars
        return taken


def context_of(events: list[Event]) -> Context:
    """The context of a room from its events in log order."""
    found = Context()
    for event in events:
        found.add(event)
    return found
