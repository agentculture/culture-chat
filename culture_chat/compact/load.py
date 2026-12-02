"""A room's context and its load: the one definition the compact program and the page share.

Design record Decision 11 (culture-agents ``docs/d3/part-two-design.md``): **the context of a
conversation** is its compactions followed by the messages after the last one; **the load** is
the number of messages in that context, and an estimate of their size, against a budget set per
room. This module reads a room's events (in log order, as a replay gives them) and keeps:

- the room's compactions (``room.compaction`` without ``thread``), in the order they came;
- the room's own messages after the last compaction: each top-level ``message.post`` (a run's
  post included; thread replies are a thread's conversation, not the room's) whose place in
  display order is after the compaction's ``last`` message. A compaction drops every kept
  message up to its ``last``; when this reader does not hold ``last``, up to the compaction
  itself.

The size is counted in characters of text, the compactions' and the messages': an estimate, not
the model's tokens (no tokenizer is run here). Memory grows with the load itself: a compaction
frees what it covers. Pure: no I/O, no HTTP, so the web program imports it too.

What an agent's context needs later (spec claim c54): an agent is given the compactions of the
room in this order, then the messages after the last one, which :class:`Context` computes from
the events alone: each compaction names its ``first`` and ``last`` message, its model and its
text, and its own place in the log. A message that reaches the home node after a compaction but
takes a place inside its stretch in display order (a late message from another node) is in
neither: that gap is written in ``docs/compact.md``.
"""

from __future__ import annotations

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
    messages: int  # messages after the last compaction
    chars: int  # their characters and the compactions' together
    compactions: int

    def over(self, budget: Budget) -> bool:
        return self.messages > budget.messages or self.chars > budget.chars

    def share(self, budget: Budget) -> float:
        """How full the context is, 0 to 1 (the fuller of the two measures)."""
        return min(1.0, max(self.messages / budget.messages, self.chars / budget.chars))


@dataclass(frozen=True)
class Entry:
    """One message after the last compaction: no text, only what the load and a stretch need."""

    order: tuple
    id: str
    chars: int
    position: int = 0  # its position in the node's log, when the reader knows it


@dataclass
class Context:
    compactions: list[Event] = field(default_factory=list)
    tail: list[Entry] = field(default_factory=list)
    #: How many messages each compaction took out of the tail here, by its id.
    covered: dict[str, int] = field(default_factory=dict)
    _compacted_chars: int = 0

    def add(self, event: Event, position: int = 0) -> None:
        if not in_room_conversation(event):
            return
        if event.get("type") == POST:
            self.tail.append(Entry(order(event), event["id"], len(text_of(event)), position))
            return
        last = (event.get("data") or {}).get("last")
        held = next((e.order for e in self.tail if e.id == last), None)
        until = held if held is not None else order(event)
        kept = [e for e in self.tail if e.order > until]
        self.covered[event["id"]] = len(self.tail) - len(kept)
        self.tail = kept
        self.compactions.append(event)
        self._compacted_chars += len(text_of(event))

    @property
    def load(self) -> Load:
        chars = self._compacted_chars + sum(e.chars for e in self.tail)
        return Load(len(self.tail), chars, len(self.compactions))

    def tail_over(self, budget: Budget) -> bool:
        """Whether the messages after the last compaction alone pass the budget: what makes the
        program compact by itself (the compactions' own text never does, or each compaction
        would ask for the next)."""
        chars = sum(e.chars for e in self.tail)
        return len(self.tail) > budget.messages or chars > budget.chars

    def stretch(self, keep: int, most: int, most_chars: int) -> list[Entry]:
        """The oldest messages after the last compaction, leaving the newest ``keep`` out, at most
        ``most`` of them and ``most_chars`` characters (always at least one when any is left)."""
        candidates = sorted(self.tail, key=lambda e: e.order)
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
