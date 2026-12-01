"""Back off from a repeated, identical error, and log it once (``culture-chat bridge run``).

A broken or absent core must not be polled and logged every half second. Each key
(a run id) that fails waits ``first`` seconds before it is tried again, twice as
long after each repeat of the same error, up to ``cap``. :meth:`Backoff.failed`
says whether the error is new for that key (log it) or a repeat (do not).
"""

from __future__ import annotations

import time
from collections.abc import Callable


class Backoff:
    def __init__(
        self,
        first: float = 0.5,
        cap: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.first, self.cap, self.clock = first, cap, clock
        self._state: dict[str, tuple[str, float, float]] = {}  # key -> (error, delay, next try)

    def ready(self, key: str) -> bool:
        found = self._state.get(key)
        return found is None or self.clock() >= found[2]

    def delay(self, key: str) -> float:
        found = self._state.get(key)
        return found[1] if found else 0.0

    def failed(self, key: str, error: str) -> bool:
        """Record a failure; ``True`` when ``error`` is new for ``key`` (log it)."""
        last = self._state.get(key)
        repeat = last is not None and last[0] == error
        delay = min(self.cap, max(last[1], self.first) * 2) if repeat else self.first
        self._state[key] = (error, delay, self.clock() + delay)
        return not repeat

    def ok(self, key: str) -> None:
        self._state.pop(key, None)
