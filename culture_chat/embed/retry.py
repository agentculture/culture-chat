"""How often one message is tried, and the messages set aside, for the embed program's loop.

A failure is either the gateway's as a whole or one message's (``gateway.GatewayError.kind``):

- the gateway as a whole (unreachable, a hold, a status that cannot be read, a 429, a redirect,
  or a 401, 403, 404 or a 503 ``role_unverified``: the key, or no route for the model):
  nothing is counted against any message; the pass ends and the next one tries again;
- one message's (an answer that is not 256 numbers in float32's range, an answer over 1 MiB, the
  database refusing that one vector): one attempt is counted against it, and it waits
  :data:`BACKOFF_S` seconds (doubled after each attempt, at most :data:`BACKOFF_MAX_S`) while the
  queue moves on; after :data:`MAX_ATTEMPTS` attempts, or at once for any other 4xx (the
  gateway refused it), it is set aside;
- a 5xx, a deadline passed or an answer broken off may be either: it counts as that message's
  failure, unless :data:`GATEWAY_STREAK` different messages in a row ended that way, which reads
  as the gateway failing: their attempts are forgotten and nothing more is counted until a
  message gets an answer again.

The set-aside list holds at most :data:`ASIDE_MAX` messages (the oldest is dropped past it), each
with its id, room and reason; its length is in the status document. Each one is tried again
:data:`ASIDE_RETRY_S` seconds after it was set aside, and after a restart (the saved position of
its room is held back before it; ``follow.Follower.save``).
"""

from __future__ import annotations

import collections
import time
from collections.abc import Callable
from dataclasses import dataclass

from culture_chat.embed.follow import Message

MAX_ATTEMPTS = 5
BACKOFF_S = 30.0
BACKOFF_MAX_S = 1800.0
GATEWAY_STREAK = 3
ASIDE_MAX = 1000
ASIDE_RETRY_S = 6 * 3600.0


@dataclass(frozen=True)
class Aside:
    message: Message
    reason: str
    at: float


class Ledger:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.tries: dict[str, tuple[int, float]] = {}  # id -> (attempts, not before)
        self.aside: collections.OrderedDict[str, Aside] = collections.OrderedDict()
        self.streak: list[str] = []

    def due(self, message: Message) -> bool:
        return self.tries.get(message.id, (0, 0.0))[1] <= self.clock()

    def succeeded(self, message: Message) -> None:
        self.tries.pop(message.id, None)
        self.streak.clear()

    def suspect(self, message: Message) -> bool:
        """Count a 5xx-like failure of ``message``; true when it reads as the gateway failing
        (and then no attempt is counted against the messages of the streak)."""
        if message.id not in self.streak:
            self.streak.append(message.id)
        if len(self.streak) < GATEWAY_STREAK:
            return False
        for message_id in self.streak:
            self.tries.pop(message_id, None)
        return True

    def failed(self, message: Message, reason: str, *, permanent: bool = False) -> Aside | None:
        """Count one failure of ``message`` alone; the :class:`Aside` when it is set aside now
        (the caller then asks :meth:`overflow` for the one that left the full list, if any)."""
        attempts = self.tries.pop(message.id, (0, 0.0))[0] + 1
        if not permanent and attempts < MAX_ATTEMPTS:
            wait = min(BACKOFF_S * 2 ** (attempts - 1), BACKOFF_MAX_S)
            self.tries[message.id] = (attempts, self.clock() + wait)
            return None
        aside = Aside(message, reason, self.clock())
        self.aside[message.id] = aside
        return aside

    def overflow(self) -> Aside | None:
        """The oldest set-aside message, dropped when the list is over :data:`ASIDE_MAX`."""
        if len(self.aside) <= ASIDE_MAX:
            return None
        return self.aside.popitem(last=False)[1]

    def due_again(self) -> list[Message]:
        """The set-aside messages whose :data:`ASIDE_RETRY_S` has passed, taken off the list."""
        now, found = self.clock(), []
        while self.aside:
            oldest = next(iter(self.aside.values()))
            if now - oldest.at < ASIDE_RETRY_S:
                break
            self.aside.popitem(last=False)
            found.append(oldest.message)
        return found
