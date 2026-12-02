"""A grant carries a level, ``read`` or ``write``, in the node's copy of the registry.

No Postgres: the reader is a function the test controls (``culture_chat/server/registry.py``).
One decision, :meth:`Registry.may_send`, sits beside :meth:`Registry.may_see`; a level that
is neither ``read`` nor ``write`` is read, never write.
"""

from __future__ import annotations

import asyncio

from culture_chat.server.registry import Registry

ANN, BEN = "ann@example.com", "ben@example.com"
ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"
OTHER = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.3"
APPROVED, READ, WRITE = "approved", "read", "write"
SAFETY = 5.0


class Reader:
    def __init__(self, rows) -> None:
        self.rows = rows

    def __call__(self):
        return list(self.rows)


def _run(scenario) -> None:
    asyncio.run(asyncio.wait_for(scenario(), 30))


async def _started(registry: Registry) -> asyncio.Task:
    task = asyncio.create_task(registry.run())
    assert await registry.check(), "the first read did not succeed"
    return task


def test_a_read_grant_is_seen_and_not_written_to() -> None:
    async def scenario() -> None:
        rows = [(ANN, APPROVED, ROOM, READ), (ANN, APPROVED, OTHER, WRITE)]
        registry = Registry(Reader(rows), every=0.01)
        task = await _started(registry)
        try:
            assert registry.may_see(ANN, ROOM)
            assert not registry.may_send(ANN, ROOM)
            assert registry.may_see(ANN, OTHER)
            assert registry.may_send(ANN, OTHER)
        finally:
            task.cancel()

    _run(scenario)


def test_a_row_with_no_level_is_a_write_grant_and_an_unknown_level_is_read() -> None:
    async def scenario() -> None:
        rows = [(ANN, APPROVED, ROOM), (BEN, APPROVED, ROOM, "admin")]
        registry = Registry(Reader(rows), every=0.01)
        task = await _started(registry)
        try:
            assert registry.may_send(ANN, ROOM)
            assert registry.may_see(BEN, ROOM)
            assert not registry.may_send(BEN, ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_no_grant_and_no_approval_means_no_write() -> None:
    async def scenario() -> None:
        rows = [(ANN, "removed", ROOM, WRITE), (BEN, APPROVED, None, None)]
        registry = Registry(Reader(rows), every=0.01)
        task = await _started(registry)
        try:
            assert not registry.may_send(ANN, ROOM)
            assert not registry.may_send(BEN, ROOM)
            assert not registry.may_send("nobody@example.com", ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_a_change_of_level_reaches_the_copy_with_the_next_read_and_is_announced() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, APPROVED, ROOM, WRITE)])
        registry = Registry(reader, every=0.01)
        task = await _started(registry)
        try:
            seen = asyncio.Event()
            registry.listeners.append(seen.set)
            reader.rows = [(ANN, APPROVED, ROOM, READ)]  # downgraded in Postgres
            await asyncio.wait_for(seen.wait(), SAFETY)
            assert registry.may_see(ANN, ROOM)
            assert not registry.may_send(ANN, ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_a_creators_own_grant_is_write_until_postgres_says_otherwise() -> None:
    async def scenario() -> None:
        registry = Registry(Reader([(ANN, APPROVED, None, None)]), every=0.01)
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            assert registry.may_see(ANN, ROOM)
            assert registry.may_send(ANN, ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_an_expired_copy_allows_no_send() -> None:
    async def scenario() -> None:
        registry = Registry(Reader([(ANN, APPROVED, ROOM, WRITE)]), every=0.01)
        task = await _started(registry)
        try:
            registry.expired = True
            assert not registry.may_send(ANN, ROOM)
        finally:
            task.cancel()

    _run(scenario)
