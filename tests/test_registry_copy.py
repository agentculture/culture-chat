"""The node's in-memory copy of people and grants (``culture_chat/server/registry.py``).

No Postgres here: the reader is a function the test controls and the clock is a number the
test moves, so the 10 minutes are checked with the real default without waiting for them.
Waits are on events the registry signals; a timeout only fails a broken test.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from culture_chat.server import registry as reg_mod
from culture_chat.server.registry import Registry

ANN, BEN = "ann@example.com", "ben@example.com"
ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"
SAFETY = 5.0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Reader:
    """Rows to return, or an error to raise, as the test says."""

    def __init__(self, rows) -> None:
        self.rows, self.error, self.calls = rows, None, 0
        self.gate: threading.Event | None = None

    def __call__(self):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait()
        if self.error is not None:
            raise self.error
        return list(self.rows)


def _run(scenario) -> None:
    asyncio.run(asyncio.wait_for(scenario(), 30))


async def _started(registry: Registry) -> asyncio.Task:
    task = asyncio.create_task(registry.run())
    assert await registry.check(), "the first read did not succeed"
    return task


def _changed(registry: Registry) -> asyncio.Event:
    seen = asyncio.Event()
    registry.listeners.append(seen.set)
    return seen


def test_the_owners_numbers_are_the_defaults() -> None:
    assert reg_mod.MAX_STALE == 600.0  # 10 minutes without a successful check
    assert 0 < reg_mod.REFRESH_EVERY <= 0.5  # leaves room under the 1 second


def test_a_read_fills_the_copy_and_decisions_come_from_it() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, "approved", ROOM), (BEN, "invited", None)])
        registry = Registry(reader, every=0.01)
        task = await _started(registry)
        try:
            assert registry.state(ANN) == "approved"
            assert registry.approved(ANN)
            assert registry.may_see(ANN, ROOM)
            assert registry.state(BEN) == "invited"
            assert not registry.approved(BEN)
            assert not registry.may_see(BEN, ROOM)
            assert registry.state("nobody@example.com") is None
            changed = _changed(registry)
            reader.rows = [(ANN, "approved", None)]  # the grant is revoked
            await asyncio.wait_for(changed.wait(), SAFETY)
            assert registry.approved(ANN)
            assert not registry.may_see(ANN, ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_an_email_is_compared_in_lowercase() -> None:
    """The registry holds lowercase emails (migration 0004); a question in any case finds it.
    A row that is not lowercase is skipped (``tests/test_registry_rows.py``)."""

    async def scenario() -> None:
        registry = Registry(Reader([(ANN, "approved", ROOM)]), every=0.01)
        task = await _started(registry)
        try:
            assert registry.approved(ANN)
            assert registry.approved("ANN@example.com")
            assert registry.may_see("ANN@EXAMPLE.COM", ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_unreachable_keeps_the_copy_refuses_new_and_closes_after_10_minutes() -> None:
    async def scenario() -> None:
        clock, reader = Clock(), Reader([(ANN, "approved", ROOM)])
        registry = Registry(reader, every=0.01, clock=clock)
        task = await _started(registry)
        try:
            reader.error = OSError("connection refused")
            assert not await registry.check()  # a new person session is refused at once
            clock.now += 599.0
            assert not await registry.check()  # a later read fails too, and so it goes on
            assert registry.approved(ANN)
            assert registry.may_see(ANN, ROOM)  # open: the copy
            assert not registry.expired
            changed = _changed(registry)
            clock.now += 2.0  # 601 s after the last successful read
            await asyncio.wait_for(changed.wait(), SAFETY)
            assert registry.expired
            assert not registry.approved(ANN)
            assert not registry.may_see(ANN, ROOM)
            reader.error = None  # Postgres answers again
            assert await registry.check()
            assert not registry.expired
            assert registry.approved(ANN)
        finally:
            task.cancel()

    _run(scenario)


def test_a_read_that_never_returns_blocks_neither_the_loop_nor_the_10_minutes() -> None:
    async def scenario() -> None:
        clock, reader = Clock(), Reader([(ANN, "approved", ROOM)])
        registry = Registry(reader, every=0.01, signin_wait=0.2, clock=clock)
        task = await _started(registry)
        reader.gate = threading.Event()  # every read from now on hangs
        try:
            before = time.monotonic()
            for _ in range(20):  # the loop keeps turning while a read hangs
                await asyncio.sleep(0.01)
            turned = time.monotonic() - before
            assert turned < 1.0, f"the loop was held for {turned:.2f} s"
            assert not await registry.check()  # a sign-in gives up after signin_wait
            changed = _changed(registry)
            clock.now += 601.0
            await asyncio.wait_for(changed.wait(), SAFETY)
            assert registry.expired
            assert not registry.approved(ANN)
        finally:
            reader.gate.set()
            task.cancel()

    _run(scenario)


def test_the_age_of_the_copy_is_known() -> None:
    async def scenario() -> None:
        clock = Clock()
        registry = Registry(Reader([]), every=0.01, clock=clock)
        assert registry.age() is None  # never read
        task = await _started(registry)
        try:
            reader_age = registry.age()
            assert reader_age is not None
            assert reader_age >= 0
        finally:
            task.cancel()

    _run(scenario)


@pytest.mark.parametrize(
    ("name", "value", "ok"),
    [
        ("CULTURE_CHAT_REGISTRY_MAX_STALE", "2", True),
        ("CULTURE_CHAT_REGISTRY_MAX_STALE", "601", False),  # never past the owner's 10 minutes
        ("CULTURE_CHAT_REGISTRY_MAX_STALE", "0", False),
        ("CULTURE_CHAT_REGISTRY_REFRESH", "0.1", True),
        ("CULTURE_CHAT_REGISTRY_REFRESH", "2", False),  # would break the 1 second
        ("CULTURE_CHAT_REGISTRY_REFRESH", "x", False),
    ],
)
def test_the_injectable_numbers_stay_within_the_owners_bounds(name, value, ok) -> None:
    if ok:
        assert reg_mod.settings({name: value})
    else:
        with pytest.raises(ValueError):
            reg_mod.settings({name: value})
