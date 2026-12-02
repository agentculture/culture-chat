"""A creator's grant whose write fails for good, or hangs (``Registry.record`` and the retries).

No Postgres here: the reader and the writer are functions the test controls. A write the
writer marks ``permanent`` (an integrity error, such as a person's row gone) is never retried
and leaves the copy at once; a read that shows the person absent or not approved ends the
node's own hold of the grant; and a write that hangs is never joined by a second one.
"""

from __future__ import annotations

import asyncio
import threading

from culture_chat.server import registry as reg_mod
from culture_chat.server.registry import Registry

ANN = "ann@example.com"
ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"
OTHER = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.3"
APPROVED = "approved"


class Gone(Exception):
    """What the database writer raises for an integrity error: trying again cannot help."""

    permanent = True


class Db:
    """People and grants as Postgres would hold them, with a foreign key from grants."""

    def __init__(self) -> None:
        self.people = {ANN: APPROVED}
        self.grants: list[tuple[str, str, str]] = []
        self.calls = 0
        self.away = False  # every write fails for a reason that may pass

    def read(self):
        rows = []
        for email, state in self.people.items():
            mine = [g for g in self.grants if g[0] == email]
            rows += [(email, state, g[1], g[2]) for g in mine] or [(email, state, None, None)]
        return rows

    def write(self, email: str, room: str) -> None:
        self.calls += 1
        if self.away:
            raise ConnectionError("the database is away")
        if email not in self.people:
            raise Gone("insert or update on table grants violates a foreign key")
        if not any(g[:2] == (email, room) for g in self.grants):
            self.grants.append((email, room, "write"))


def _run(scenario) -> None:
    asyncio.run(asyncio.wait_for(scenario(), 30))


async def _started(registry: Registry) -> asyncio.Task:
    task = asyncio.create_task(registry.run())
    assert await registry.check()
    return task


def test_a_permanent_failure_is_not_retried_and_the_grant_is_dropped() -> None:
    async def scenario() -> None:
        db = Db()
        logs: list[str] = []
        registry = Registry(
            db.read, write_grant=db.write, every=0.01, retry_every=0.01, log=logs.append
        )
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            del db.people[ANN]  # the operator deletes her before the write lands
            assert not await registry.record(ANN, ROOM)
            assert not registry._added  # dropped at once, not kept for a retry
            await asyncio.sleep(0.1)  # ten retry periods
            assert db.calls == 1
            assert any("dropped" in line for line in logs)
            db.people[ANN] = APPROVED  # added again, with no grant
            assert await registry.check()
            assert not registry.may_see(ANN, ROOM)
            assert not registry.may_send(ANN, ROOM)
            await asyncio.sleep(0.1)
            assert db.grants == []
        finally:
            task.cancel()
            registry.close()

    _run(scenario)


def test_a_read_that_shows_the_person_gone_ends_a_grant_that_is_still_retried() -> None:
    async def scenario() -> None:
        db = Db()
        db.away = True
        registry = Registry(db.read, write_grant=db.write, every=0.01, retry_every=0.01)
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            assert not await registry.record(ANN, ROOM)
            assert registry.may_send(ANN, ROOM)  # kept while the write may still land
            del db.people[ANN]
            assert await registry.check()
            assert not registry._added
            db.away = False
            db.people[ANN] = APPROVED
            assert await registry.check()
            assert not registry.may_send(ANN, ROOM)
            calls = db.calls
            await asyncio.sleep(0.1)
            assert db.calls == calls  # the retry stopped with the grant
            assert db.grants == []
        finally:
            task.cancel()
            registry.close()

    _run(scenario)


def test_a_person_no_longer_approved_loses_the_added_grant_for_good() -> None:
    async def scenario() -> None:
        db = Db()
        db.away = True
        registry = Registry(db.read, write_grant=db.write, every=0.01, retry_every=0.01)
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            db.people[ANN] = "banned"
            assert await registry.check()
            db.people[ANN] = APPROVED
            assert await registry.check()
            assert not registry.may_see(ANN, ROOM)
        finally:
            task.cancel()
            registry.close()

    _run(scenario)


def test_a_write_that_hangs_is_never_joined_by_another(monkeypatch) -> None:
    monkeypatch.setattr(reg_mod, "WRITE_WAIT", 0.02)
    release = threading.Event()
    calls: list[tuple[str, str]] = []

    def hang(email: str, room: str) -> None:
        calls.append((email, room))
        release.wait(30)

    async def scenario() -> None:
        registry = Registry(
            lambda: [(ANN, APPROVED, None, None)], write_grant=hang, every=0.01, retry_every=0.005
        )
        task = await _started(registry)
        before = threading.active_count()
        try:
            registry.expect(ANN, ROOM)
            registry.expect(ANN, OTHER)
            assert not await registry.record(ANN, ROOM)
            assert not await registry.record(ANN, OTHER)
            await asyncio.sleep(0.3)  # sixty retry periods
            assert len(calls) == 1
            assert threading.active_count() <= before + 2  # the hung write, a read at most
            assert registry.may_send(ANN, OTHER)  # both still held while unwritten
        finally:
            release.set()
            task.cancel()
            registry.close()

    _run(scenario)


def test_the_retry_writes_the_next_grant_once_the_hung_write_returns(monkeypatch) -> None:
    monkeypatch.setattr(reg_mod, "WRITE_WAIT", 0.02)
    release = threading.Event()
    written: list[tuple[str, str]] = []

    def slow(email: str, room: str) -> None:
        release.wait(30)
        written.append((email, room))

    async def scenario() -> None:
        registry = Registry(
            lambda: [(ANN, APPROVED, None, None)], write_grant=slow, every=0.01, retry_every=0.005
        )
        task = await _started(registry)
        try:
            registry.expect(ANN, ROOM)
            registry.expect(ANN, OTHER)
            assert not await registry.record(ANN, ROOM)
            assert not await registry.record(ANN, OTHER)
            release.set()
            for _ in range(200):
                if (ANN, OTHER) in written:
                    break
                await asyncio.sleep(0.01)
            assert (ANN, OTHER) in written
        finally:
            task.cancel()
            registry.close()

    _run(scenario)


def test_expect_returns_its_undo() -> None:
    registry = Registry(lambda: [])
    undo = registry.expect(ANN, ROOM)
    assert (ANN, ROOM) in registry._added
    undo()
    assert not registry._added
