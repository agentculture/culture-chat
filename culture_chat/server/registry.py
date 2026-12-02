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
early. A write that fails for a reason that may pass (no connection, a timeout) is retried every
:data:`RETRY_EVERY` seconds while the node runs, and the grant stays in the copy meanwhile; only
a restart of the node before it succeeds loses it. A write Postgres refuses for good (an
integrity error: the person's row is gone, a check fails; the writer marks it ``permanent``) is
not retried, and the grant leaves the copy at once. So does any added grant whose person a read
shows absent or not approved: a person the operator deleted and then added again gets no grant
the operator did not give. One write runs at a time: while a write has not returned, no other
is started (a write that hangs holds one thread, never one per retry), and the writer's
connection carries a statement and a lock timeout (``culture_chat.db.connect``).

A row whose email is not lowercase is refused by migration 0004; a copy read from a database
that still holds one skips that row (and logs it once), never merges it with the lowercase one.
Should two rows still name one person with different states, the most restrictive state wins.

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

from culture_chat.server.registry_rows import READ, WRITE, Level, Row, Snapshot

__all__ = ["READ", "WRITE", "Level", "Registry", "Row", "Snapshot", "settings"]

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

#: What one write of a creator's grant came to: written, to try again, or refused for good.
WRITTEN, LATER, NEVER = "written", "later", "never"

Reader = Callable[[], Iterable[Row]]
GrantWriter = Callable[[str, str], None]  # (email, room): record the grant in Postgres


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


def _settled(item: tuple[str, str], need: int | None, number: int, fresh: Snapshot) -> bool:
    """Whether read ``number`` ends the node's own hold of an added grant."""
    written_before = need is not None and need <= number
    return written_before or fresh.people.get(item[0]) != "approved"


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
        #: The write of a grant now running in its thread, if any (one at a time).
        self._writing: asyncio.Future | None = None
        #: The emails last logged as refused rows (not lowercase), so each set is logged once.
        self._refused: frozenset[str] = frozenset()
        self.copy = Snapshot()
        self.last_ok: float | None = None  # when the last successful read started
        self.failing: str | None = None  # why the last read failed, while it does
        self.failing_class = ""  # the class name of that failure (``server/report.py``)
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

    def rooms(self, email: str) -> set[str]:
        """Every room for which :meth:`level` is not ``None``: the rooms the person holds a
        grant for in the copy, and those the node added for it as their creator."""
        email = email.lower()
        if not self.approved(email):
            return set()
        held = set(self.copy.grants.get(email, {}))
        return held | {room for who, room in self._added if who == email}

    def expect(self, email: str, room: str) -> Callable[[], None]:
        """Add the creator's grant to the copy now (on the loop, no I/O); see the module text.

        Returns the undo: call it when the room was not stored after all, so no grant is
        kept, or later written, for a room that does not exist."""
        item = (email.lower(), room)
        self._added[item] = None
        return lambda: self.forget(*item)

    def forget(self, email: str, room: str) -> None:
        """Drop a grant :meth:`expect` added and not yet settled (a room that was not stored)."""
        self._added.pop((email.lower(), room), None)

    async def record(self, email: str, room: str) -> bool:
        """Write the creator's grant to Postgres off the loop, waiting at most
        :data:`WRITE_WAIT`; ``False`` when it could not be written (it is retried while that
        may pass, and the copy keeps it meanwhile). Call :meth:`expect` first."""
        item = (email.lower(), room)
        if self.write_grant is None:
            return False
        if await self._attempt(item):
            return True
        if item in self._added:
            self.log("cannot write the grant for a new room yet; it is retried")
            self._retry_later()
        return False

    async def _attempt(self, item: tuple[str, str]) -> bool:
        """One write of a grant still added; a refusal for good drops it from the copy."""
        if self._added.get(item, 0) is not None:  # settled or dropped meanwhile
            return False
        outcome = await self._try(item)
        if outcome == WRITTEN:
            self._written(item)
        elif outcome == NEVER and self._added.pop(item, 0) is None:
            self.log("the database refused the grant for a new room; it is dropped, not retried")
        return outcome == WRITTEN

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
        """Try again, each unwritten grant in turn, until none is left to write."""
        while True:
            pending = [item for item, need in self._added.items() if need is None]
            if not pending:
                return
            await asyncio.sleep(self.retry_every)
            for item in pending:
                await self._attempt(item)

    async def _try(self, item: tuple[str, str]) -> str:
        """One write off the loop, waiting at most :data:`WRITE_WAIT`: :data:`WRITTEN`,
        :data:`LATER`, or :data:`NEVER` when the writer says the refusal is ``permanent``.

        No write starts while an earlier one has not returned: a write that hangs keeps its
        one thread (until the statement timeout ends it), and the retries wait for it."""
        if self._writing is not None and not self._writing.done():
            return LATER
        loop = asyncio.get_running_loop()
        done = self._writing = _in_thread(loop, lambda: self._write_one(item))
        try:
            await asyncio.wait_for(asyncio.shield(done), WRITE_WAIT)
        except Exception as exc:  # the connection, or the wait: the retry loop tries again
            done.add_done_callback(lambda f: f.exception())  # a late failure is read, not lost
            return NEVER if getattr(exc, "permanent", False) is True else LATER
        return WRITTEN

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
        if fresh.refused != self._refused:
            self._refused = fresh.refused
            if fresh.refused:
                self.log(
                    f"{len(fresh.refused)} row(s) of the registry name an email that is not "
                    "lowercase and are skipped: that person is refused until it is fixed "
                    "(docs/database.md)"
                )
        # a read that began after the write has the row, or it was removed; and an added
        # grant of a person this read shows absent or not approved is gone with the person
        for item in [i for i, need in self._added.items() if _settled(i, need, number, fresh)]:
            del self._added[item]
        if changed:
            self._notify()

    def _read_failed(self, error: BaseException) -> None:
        why = str(error) or type(error).__name__
        if self.failing is None:
            self.log(
                f"cannot read the registry of people: {why}; open person sessions keep "
                "the last copy, new ones are refused"
            )
        self.failing, self.failing_class = why, type(error).__name__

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
