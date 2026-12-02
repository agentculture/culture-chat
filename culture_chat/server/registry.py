"""The node's in-memory copy of the registry of people and grants (design record Decision 4).

People and grants live in Postgres (Decision 13). The node never calls Postgres on its event
loop: :meth:`Registry.run` reads the whole registry in a daemon thread every
:data:`REFRESH_EVERY` seconds, one read at a time, and swaps the copy in on the loop. Every
decision (may this person open a session, see this room, go on) is made from the copy, with no
I/O. After each swap the listeners are called, on the loop, so the node closes the sessions of
people no longer approved and filters delivery by the new grants: a change in Postgres reaches
an open session within one refresh and one read.

While Postgres cannot be read (an error, or a read that does not return), the copy stays as it
was: open person sessions keep receiving on it, a new person session is refused (a sign-in
waits for a read that started after it, :meth:`Registry.check`), and nothing that agents do
depends on any of this. After :data:`MAX_STALE` seconds (10 minutes, the owner's answer of
2026-12-02) without a successful read the copy is *expired*: every decision says no, the
listeners close every person session, and new ones are refused until a read succeeds. The
expiry is checked on the loop on every tick, so a read that hangs cannot postpone it.

Standard library only: the reader is a plain function (``culture_chat.db.registry``), so this
module never loads psycopg.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

#: Seconds between two reads of the registry; well under the 1 second a change may take.
REFRESH_EVERY = 0.25
#: Seconds without a successful read after which person sessions are closed (10 minutes).
MAX_STALE = 600.0
#: Seconds a person's sign-in waits for a fresh read before it is refused.
SIGNIN_WAIT = 5.0
#: The variables that may shorten these numbers (for tests), never lengthen them past the
#: owner's bounds: the refresh stays at most 1 second, the stale limit at most 10 minutes.
REFRESH_ENV = "CULTURE_CHAT_REGISTRY_REFRESH"
MAX_STALE_ENV = "CULTURE_CHAT_REGISTRY_MAX_STALE"

Row = tuple[str, str, "str | None"]  # (email, state, room or None)
Reader = Callable[[], Iterable[Row]]


@dataclass(frozen=True)
class Snapshot:
    """People by lowercase email (their state) and the rooms each holds a grant for."""

    people: Mapping[str, str] = field(default_factory=dict)
    grants: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @classmethod
    def of(cls, rows: Iterable[Row]) -> Snapshot:
        people: dict[str, str] = {}
        grants: dict[str, set[str]] = {}
        for email, state, room in rows:
            email = email.lower()
            people[email] = state
            if room is not None:
                grants.setdefault(email, set()).add(room)
        return cls(people, {e: frozenset(r) for e, r in grants.items()})


def _number(environ: Mapping[str, str], name: str, default: float, top: float) -> float:
    text = environ.get(name)
    if text is None or not text.strip():
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name} is not a number of seconds: {text!r}") from None
    if not (math.isfinite(value) and 0 < value <= top):
        raise ValueError(f"{name} must be more than 0 and at most {top:g} seconds")
    return value


def settings(environ: Mapping[str, str]) -> dict[str, float]:
    """``every`` and ``max_stale`` from the environment, within the owner's bounds."""
    return {
        "every": _number(environ, REFRESH_ENV, REFRESH_EVERY, 1.0),
        "max_stale": _number(environ, MAX_STALE_ENV, MAX_STALE, MAX_STALE),
    }


def _log(line: str) -> None:
    print(f"culture-chat: {line}", file=sys.stderr, flush=True)


def _in_thread(loop: asyncio.AbstractEventLoop, read: Reader) -> asyncio.Future:
    """Run ``read`` in a daemon thread (a hung read never keeps the process from exiting)."""
    future = loop.create_future()

    def settle(rows, error) -> None:
        if not future.done():
            future.set_exception(error) if error else future.set_result(rows)

    def work() -> None:
        try:
            rows, error = list(read()), None
        except BaseException as exc:  # reported to the loop, never raised in the thread
            rows, error = None, exc
        with contextlib.suppress(RuntimeError):  # the loop closed while the read hung
            loop.call_soon_threadsafe(settle, rows, error)

    threading.Thread(target=work, name="culture-chat-registry", daemon=True).start()
    return future


class Registry:
    """The copy, how fresh it is, and the task that keeps it fresh."""

    def __init__(
        self,
        read: Reader,
        *,
        every: float = REFRESH_EVERY,
        max_stale: float = MAX_STALE,
        signin_wait: float = SIGNIN_WAIT,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = _log,
    ):
        self.read, self.every, self.max_stale = read, every, max_stale
        self.signin_wait, self.clock, self.log = signin_wait, clock, log
        self.copy = Snapshot()
        self.last_ok: float | None = None  # when the last successful read started
        self.failing: str | None = None  # why the last read failed, while it does
        self.expired = False
        #: Called on the loop after the copy changed or expired.
        self.listeners: list[Callable[[], None]] = []
        #: Sign-ins waiting for a read: (the number of the first read that counts, its future).
        self._waiters: list[tuple[int, asyncio.Future]] = []
        self._reads = 0  # how many reads have started
        self._kick: asyncio.Event | None = None

    # -- decisions, from the copy only ----------------------------------------------

    def state(self, email: str) -> str | None:
        return self.copy.people.get(email.lower())

    def approved(self, email: str) -> bool:
        return not self.expired and self.state(email) == "approved"

    def may_see(self, email: str, room: str | None) -> bool:
        """Whether the person holds a grant for ``room`` in the copy (and the copy is usable)."""
        grants = self.copy.grants.get(email.lower(), frozenset())
        return self.approved(email) and room in grants

    def age(self) -> float | None:
        """Seconds since the last successful read started; ``None`` before the first."""
        return None if self.last_ok is None else self.clock() - self.last_ok

    # -- keeping it fresh ---------------------------------------------------------

    async def check(self) -> bool:
        """Whether a read that started after this call succeeds within ``signin_wait``."""
        loop = asyncio.get_running_loop()
        waiter = (self._reads + 1, loop.create_future())  # a read already running does not count
        self._waiters.append(waiter)
        if self._kick is not None:
            self._kick.set()
        try:
            return await asyncio.wait_for(asyncio.shield(waiter[1]), self.signin_wait)
        except TimeoutError:
            return False
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)

    async def run(self) -> None:
        """Read, swap, notify; forever. Cancel the task to stop it."""
        self._kick = asyncio.Event()
        loop = asyncio.get_running_loop()
        while True:
            started, self._reads = self.clock(), self._reads + 1
            number = self._reads
            reading = _in_thread(loop, self.read)
            while not reading.done():
                await asyncio.wait({reading}, timeout=self.every)
                self._check_expiry()
            error = reading.exception()
            self._finished(number, started, None if error else reading.result(), error)
            self._check_expiry()
            if not any(need > number for need, _ in self._waiters):
                self._kick.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._kick.wait(), self.every)

    def _finished(self, number: int, started: float, rows, error: BaseException | None) -> None:
        if error is None:
            fresh = Snapshot.of(rows)
            changed = fresh != self.copy or self.expired
            self.copy, self.last_ok, self.expired = fresh, started, False
            if self.failing is not None:
                self.failing = None
                self.log("the registry of people is readable again")
            if changed:
                self._notify()
        else:
            why = str(error) or type(error).__name__
            if self.failing is None:
                self.log(
                    f"cannot read the registry of people: {why}; open person sessions keep "
                    "the last copy, new ones are refused"
                )
            self.failing = why
        for _, future in [w for w in self._waiters if w[0] <= number]:
            if not future.done():
                future.set_result(error is None)

    def _check_expiry(self) -> None:
        if self.expired or self.last_ok is None:
            return
        if self.clock() - self.last_ok > self.max_stale:
            self.expired = True
            self.log(
                f"no successful read of the registry of people for {self.max_stale:g} s: "
                "person sessions are closed and refused until it answers"
            )
            self._notify()

    def _notify(self) -> None:
        for listener in tuple(self.listeners):
            listener()
