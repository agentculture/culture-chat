"""How often the compact program tries one stretch again: the backoff, the bound, the refusals.

A failure that may pass (the gateway answered 429 or 5xx, did not answer within its time, could
not be reached, answered with no text; the stretch could not be read again from the node; or an
exception the program did not expect) is counted against the room's **stretch**, named by its
first and last message ids, and kept across passes in memory:

- after the n-th such failure the room waits ``min(CAP_S, FIRST_S * 2 ** (n - 1))`` seconds
  before the stretch is tried again (30 s, 60 s, 2 min, 4 min, 8 min; the cap, 30 min, is reached
  only if :data:`MOST` is raised);
- after :data:`MOST` failures (6) the room is **set aside**: nothing is sent for that stretch
  until the operator asks again (a new ask) or the stretch changes (a compaction from elsewhere,
  or new messages when the stretch was shorter than a request);
- a **permanent refusal** (a gateway 4xx other than 401, 403, 404 and 429, or the node refusing
  the compaction)
  is keyed to the stretch too: the program does not ask again by itself for that same stretch,
  however many messages come after it; the operator's ask tries it again.

A 401, 403 or 404 from the gateway (or a 503 ``role_unverified``) is about the key or the
model's route, not the stretch: it
is not counted here at all, the pass ends and the program asks again after a pause
(``main.PAUSE_S``).

The other rooms are not held back by one room's failure. All of it is in memory: a restart
starts every count again (said in ``docs/compact.md``).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

#: The wait after the first failure that may pass, in seconds; it doubles with each one.
FIRST_S = 30.0
#: The longest wait between two tries of one stretch, in seconds.
CAP_S = 1800.0
#: The tries of one stretch after which the room is set aside.
MOST = 6

Stretch = tuple[str, str]  # its first and last message ids


@dataclass
class Trouble:
    stretch: Stretch
    failures: int = 0
    next_at: float = 0.0

    @property
    def set_aside(self) -> bool:
        return self.failures >= MOST


@dataclass
class Attempts:
    clock: Callable[[], float] = time.monotonic
    troubles: dict[str, Trouble] = field(default_factory=dict)
    refused: dict[str, Stretch] = field(default_factory=dict)

    def may_try(self, room: str, stretch: Stretch, asked: bool) -> bool:
        """Whether ``stretch`` of ``room`` may be sent now; ``asked``: the operator asked."""
        if self.refused.get(room) not in (None, stretch):
            del self.refused[room]  # the stretch changed: the refusal no longer holds
        if room in self.refused and not asked:
            return False
        trouble = self.troubles.get(room)
        if trouble is None:
            return True
        if trouble.stretch != stretch:
            del self.troubles[room]
            return True
        if trouble.set_aside:
            if not asked:
                return False
            del self.troubles[room]  # the operator asked again: a new count
            return True
        return self.clock() >= trouble.next_at

    def failed(self, room: str, stretch: Stretch) -> str:
        """Count a failure that may pass; returns what happens next, for the log."""
        trouble = self.troubles.get(room)
        if trouble is None or trouble.stretch != stretch:
            trouble = self.troubles[room] = Trouble(stretch)
        trouble.failures += 1
        if trouble.set_aside:
            return f"set aside after {trouble.failures} tries, until asked again"
        wait = min(CAP_S, FIRST_S * 2 ** (trouble.failures - 1))
        trouble.next_at = self.clock() + wait
        return f"try {trouble.failures} of {MOST}; the next in {wait:.0f} s"

    def set_aside(self, room: str, stretch: Stretch) -> bool:
        trouble = self.troubles.get(room)
        return trouble is not None and trouble.stretch == stretch and trouble.set_aside

    def refuse(self, room: str, stretch: Stretch) -> None:
        self.troubles.pop(room, None)
        self.refused[room] = stretch

    def done(self, room: str) -> None:
        self.troubles.pop(room, None)
        self.refused.pop(room, None)
