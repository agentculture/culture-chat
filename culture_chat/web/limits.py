"""How often one login may try to sign in, counted in memory.

Every sign-in attempt costs the node one ``hello.person`` (whether the person is approved is
the node's decision) and, when it succeeds, one row in ``web_sessions``. So one login may try
at most :data:`SIGN_INS` times in any :data:`SIGN_IN_WINDOW` seconds; past it the attempt is
refused (429 ``too_many_sign_ins``, with ``Retry-After``) before the node or the database is
asked. The count lives in the web program's memory and starts again at a restart. It is kept
for at most :data:`MAX_LOGINS` logins; past that the ones with no recent attempt are dropped.
"""

from __future__ import annotations

import collections
import math
import time
from collections.abc import Callable

SIGN_INS = 10
SIGN_IN_WINDOW = 60.0
MAX_LOGINS = 10000


class SignInLimit:
    """The recent sign-in attempts of each login."""

    def __init__(
        self,
        most: int = SIGN_INS,
        window: float = SIGN_IN_WINDOW,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.most, self.window, self.clock = most, window, clock
        self._tries: dict[str, collections.deque[float]] = {}

    def __len__(self) -> int:
        return len(self._tries)

    def wait(self, login: str) -> int:
        """Count one attempt by ``login``: 0 when it may go on, else whole seconds to wait."""
        now = self.clock()
        if len(self._tries) >= MAX_LOGINS:
            self._forget(now)
        tries = self._tries.setdefault(login, collections.deque())
        while tries and now - tries[0] >= self.window:
            tries.popleft()
        if len(tries) >= self.most:
            return max(1, math.ceil(self.window - (now - tries[0])))
        tries.append(now)
        return 0

    def _forget(self, now: float) -> None:
        for login, tries in tuple(self._tries.items()):
            if not tries or now - tries[-1] >= self.window:
                del self._tries[login]
