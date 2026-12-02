"""A room's creator reaches it from the moment it exists (``Registry.expect`` and ``record``).

The registry in Postgres is the one source of who may reach a room, and the node never calls
it on its event loop. A person's grant for a room cannot be written before the room's id
exists, so the node adds it to its copy at once, writes it off the loop, and keeps it in the
copy until a read that *started after* the write has been swapped in. No Postgres here: the
reader and the writer are functions the test controls, and every wait is on an event.
"""

from __future__ import annotations

import asyncio
import threading

from culture_chat.server.registry import Registry

ANN, BEN = "ann@example.com", "ben@example.com"
ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"


class Reader:
    """The rows Postgres holds now; ``hold`` makes the next read wait, after it has begun."""

    def __init__(self, rows) -> None:
        self.rows = list(rows)
        self.hold: threading.Event | None = None
        self.begun = threading.Event()
        self.late: list = []

    def __call__(self):
        rows = list(self.rows)  # the snapshot a read sees is taken when it begins
        if self.hold is not None:
            self.begun.set()
            self.hold.wait(30)
            rows = rows + self.late  # what only this old read carries, so its swap is visible
        return rows


class Writer:
    """Writes a grant into the reader's rows, or fails while ``fail`` is set."""

    def __init__(self, reader: Reader) -> None:
        self.reader, self.fail, self.calls = reader, None, 0
        self.written = threading.Event()

    def __call__(self, email: str, room: str) -> None:
        self.calls += 1
        if self.fail:
            raise RuntimeError(self.fail)
        self.reader.rows.append((email, "approved", room))
        self.written.set()


def _run(scenario) -> None:
    asyncio.run(asyncio.wait_for(scenario(), 30))


async def _started(registry: Registry) -> asyncio.Task:
    task = asyncio.create_task(registry.run())
    assert await registry.check()
    return task


def test_the_creator_reaches_its_room_at_once_and_nobody_else_does() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, "approved", None), (BEN, "approved", None)])
        registry = Registry(reader, write_grant=Writer(reader), every=0.01)
        task = await _started(registry)
        try:
            assert not registry.may_see(ANN, ROOM)
            registry.expect(ANN, ROOM)
            assert registry.may_see(ANN, ROOM)
            assert registry.may_see(ANN.upper(), ROOM)  # emails compare in lower case
            assert not registry.may_see(BEN, ROOM)
            assert not registry.may_see(ANN, ROOM + "9")
        finally:
            task.cancel()

    _run(scenario)


def test_a_read_that_began_before_the_write_does_not_take_the_grant_away() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, "approved", None)])
        writer = Writer(reader)
        registry = Registry(reader, write_grant=writer, every=0.01)
        task = await _started(registry)
        try:
            changed = asyncio.Event()
            registry.listeners.append(changed.set)
            reader.hold, reader.late = threading.Event(), [(BEN, "approved", None)]
            await asyncio.to_thread(reader.begun.wait, 10)  # a read is in flight, rows without it
            registry.expect(ANN, ROOM)
            assert await registry.record(ANN, ROOM)
            release, reader.hold = reader.hold, None
            release.set()  # the old read returns, without the grant, and is swapped in
            await asyncio.wait_for(changed.wait(), 10)
            assert registry.state(BEN) == "approved" and ROOM not in registry.copy.grants.get(
                ANN, ()
            )
            assert registry.may_see(ANN, ROOM)  # the copy lacks the grant; the creator keeps it
            assert await registry.check()  # a read that began after the write
            assert ROOM in registry.copy.grants[ANN]
            assert registry.may_see(ANN, ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_after_a_read_that_began_after_the_write_postgres_alone_decides() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, "approved", None)])
        registry = Registry(reader, write_grant=Writer(reader), every=0.01)
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            assert await registry.record(ANN, ROOM)
            assert await registry.check()
            assert registry.may_see(ANN, ROOM)  # the row is there
            reader.rows[:] = [(ANN, "approved", None)]  # an operator removes the grant
            assert await registry.check()
            assert not registry.may_see(ANN, ROOM)  # and the creator is no exception
        finally:
            task.cancel()

    _run(scenario)


def test_a_person_who_is_not_approved_or_whose_copy_expired_reaches_nothing() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, "approved", None), (BEN, "approved", None)])
        registry = Registry(reader, write_grant=Writer(reader), every=0.01)
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            registry.expect(BEN, ROOM)
            reader.rows[:] = [(ANN, "removed", None), (BEN, "approved", None)]
            assert await registry.check()
            assert not registry.may_see(ANN, ROOM)  # removed: the room goes with the state
            assert registry.may_see(BEN, ROOM)
            registry.expired = True
            assert not registry.may_see(BEN, ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_a_failed_write_is_retried_and_the_creator_keeps_its_room_meanwhile() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, "approved", None)])
        writer = Writer(reader)
        writer.fail = "postgres is away"
        registry = Registry(reader, write_grant=writer, every=0.01, retry_every=0.01)
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            assert not await registry.record(ANN, ROOM)  # reported, not raised
            assert await registry.check()  # refreshes go on; the unwritten grant is kept
            assert registry.may_see(ANN, ROOM)
            writer.fail = None  # Postgres is back; the retry writes it, by itself
            await asyncio.to_thread(writer.written.wait, 10)
            assert await registry.check()
            assert ROOM in registry.copy.grants[ANN]
            assert registry.may_see(ANN, ROOM)
        finally:
            task.cancel()

    _run(scenario)


def test_a_node_without_a_writer_keeps_the_grant_in_memory_only() -> None:
    async def scenario() -> None:
        reader = Reader([(ANN, "approved", None)])
        registry = Registry(reader, every=0.01)
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            assert not await registry.record(ANN, ROOM)
            assert registry.may_see(ANN, ROOM)
        finally:
            task.cancel()

    _run(scenario)
