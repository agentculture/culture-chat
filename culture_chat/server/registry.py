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

A grant has a level, ``read`` or ``write`` (:meth:`Registry.may_send`): a change of level
reaches the copy with the same read as a revoked grant, so it takes effect on open sessions
within one refresh.

A room's creator is the one grant the node itself adds. A person holds grants per room id, and
a room's id is the id of its ``room.create`` event, so the grant cannot exist before the room.
The node therefore (1) adds the grant to its copy at once (:meth:`Registry.expect`, before the
event is delivered, so the creator is sent its own room), (2) writes the row to Postgres off the
loop (:meth:`Registry.record`, the registry stays the one source), and (3) keeps the added grant
in the copy until a read that *started after the write finished* has been swapped in: from then
on Postgres alone decides, so an operator who removes the row takes the room from its creator
like any other, and no refresh, however it is timed against the write, can take the grant away
early. A write that fails is retried every :data:`RETRY_EVERY` seconds while the node runs, and
the grant stays in the copy meanwhile; only a restart of the node before it succeeds loses it.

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
from typing import Any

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

#: Seconds before a write of a creator's grant that failed is tried again.
RETRY_EVERY = 1.0
#: Seconds a creation waits for the write of the creator's grant before it is answered anyway.
WRITE_WAIT = 3.0

#: A grant's levels: ``read`` sees a room and sends nothing into it; ``write`` also sends.
READ, WRITE = "read", "write"

#: (email, state, room or None, level or None); a row of three, as the first release read them,
#: is a grant at ``write``.
Row = tuple[Any, ...]
Level = str
Reader = Callable[[], Iterable[Row]]
GrantWriter = Callable[[str, str], None]  # (email, room): record the grant in Postgres


@dataclass(frozen=True)
class Snapshot:
    """People by lowercase email (their state) and, for each, the level of each room's grant."""

    people: Mapping[str, str] = field(default_factory=dict)
    grants: Mapping[str, Mapping[str, Level]] = field(default_factory=dict)

    @classmethod
    def of(cls, rows: Iterable[Row]) -> Snapshot:
        people: dict[str, str] = {}
        grants: dict[str, dict[str, Level]] = {}
        for email, state, room, *rest in rows:
            email = email.lower()
            people[email] = state
            if room is not None:
                grants.setdefault(email, {})[room] = _level(rest[0] if rest else WRITE)
        return cls(people, grants)


def _level(text: str | None) -> Level:
    """``write`` only when the row says so; anything else the schema would refuse is read."""
    return WRITE if text == WRITE else READ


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

    def report(rows, error) -> None:
        with contextlib.suppress(RuntimeError):  # the loop closed while the read hung
            loop.call_soon_threadsafe(settle, rows, error)

    def work() -> None:
        try:
            rows = list(read())
        except Exception as exc:  # reported to the loop, never raised in the thread
            report(None, exc)
        except BaseException as exc:  # reported all the same, then left to end the thread
            report(None, exc)
            raise
        else:
            report(rows, None)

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
        write_grant: GrantWriter | None = None,
        retry_every: float = RETRY_EVERY,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = _log,
    ):
        self.read, self.every, self.max_stale = read, every, max_stale
        self.signin_wait, self.clock, self.log = signin_wait, clock, log
        self.write_grant, self.retry_every = write_grant, retry_every
        #: Grants the node added for a room's creator: (email, room) -> the number of the first
        #: read that started after the row was written (``None`` while it is not written).
        self._added: dict[tuple[str, str], int | None] = {}
        self._retry: asyncio.Task | None = None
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

    def level(self, email: str, room: str | None) -> Level | None:
        """The level of the person's grant for ``room`` in the copy, or ``None`` when it holds
        none or the person is not approved or the copy is expired. A room's creator holds
        ``write`` until Postgres says otherwise (:meth:`expect`)."""
        email = email.lower()
        if not self.approved(email):
            return None
        held = self.copy.grants.get(email, {}).get(room)
        if held is None and (email, room) in self._added:
            return WRITE
        return held

    def may_see(self, email: str, room: str | None) -> bool:
        """Whether the person holds a grant for ``room`` in the copy (and the copy is usable)."""
        return self.level(email, room) is not None

    def may_send(self, email: str, room: str | None) -> bool:
        """Whether the person's grant for ``room`` is at level ``write``: the one test every
        send reads (``access.Reach.send_ok``). A ``read`` grant sees the room and sends
        nothing into it."""
        return self.level(email, room) == WRITE

    def expect(self, email: str, room: str) -> None:
        """Add the creator's grant to the copy now (on the loop, no I/O); see the module text."""
        self._added[(email.lower(), room)] = None

    async def record(self, email: str, room: str) -> bool:
        """Write the creator's grant to Postgres off the loop, waiting at most
        :data:`WRITE_WAIT`; ``False`` when it could not be written (it is retried, and the
        copy keeps it meanwhile). Call :meth:`expect` first."""
        item = (email.lower(), room)
        if self.write_grant is None:
            return False
        if await self._try(item):
            self._written(item)
            return True
        self.log("cannot write the grant for a new room yet; it is retried")
        self._retry_later()
        return False

    def _write_one(self, item: tuple[str, str]) -> list:
        assert self.write_grant is not None
        self.write_grant(*item)
        return []

    def _written(self, item: tuple[str, str]) -> None:
        """The row is in Postgres: the first read to start from now on settles the grant."""
        if item in self._added:
            self._added[item] = self._reads + 1

    def _retry_later(self) -> None:
        if self._retry is None or self._retry.done():
            self._retry = asyncio.get_running_loop().create_task(self._retrying())

    async def _retrying(self) -> None:
        """Try again, each unwritten grant in turn, until all are written."""
        while True:
            pending = [item for item, need in self._added.items() if need is None]
            if not pending:
                return
            await asyncio.sleep(self.retry_every)
            for item in pending:
                if await self._try(item):
                    self._written(item)

    async def _try(self, item: tuple[str, str]) -> bool:
        """One write off the loop, waiting at most :data:`WRITE_WAIT`; whether it succeeded."""
        loop = asyncio.get_running_loop()
        done = _in_thread(loop, lambda: self._write_one(item))
        try:
            await asyncio.wait_for(asyncio.shield(done), WRITE_WAIT)
        except Exception:  # the connection, or the wait: the retry loop tries again
            done.add_done_callback(lambda f: f.exception())  # a late failure is read, not lost
            return False
        return True

    def close(self) -> None:
        """Stop retrying a write (the node is stopping)."""
        if self._retry is not None:
            self._retry.cancel()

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
            self._read_ok(number, started, rows)
        else:
            self._read_failed(error)
        for _, future in [w for w in self._waiters if w[0] <= number]:
            if not future.done():
                future.set_result(error is None)

    def _read_ok(self, number: int, started: float, rows) -> None:
        fresh = Snapshot.of(rows)
        changed = fresh != self.copy or self.expired
        self.copy, self.last_ok, self.expired = fresh, started, False
        if self.failing is not None:
            self.failing = None
            self.log("the registry of people is readable again")
        if changed:
            self._notify()
        # a read that began after the write has the row, or it was removed
        for item in [i for i, need in self._added.items() if need is not None and need <= number]:
            del self._added[item]

    def _read_failed(self, error: BaseException) -> None:
        why = str(error) or type(error).__name__
        if self.failing is None:
            self.log(
                f"cannot read the registry of people: {why}; open person sessions keep "
                "the last copy, new ones are refused"
            )
        self.failing = why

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
