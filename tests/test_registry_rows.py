"""A read of the registry made into the node's copy (``Snapshot.of``): rows not lowercase.

Migration 0004 refuses an email that is not lowercase; a database that still holds one (the
migration was not applied, or a row slipped in before it) must never let a second spelling of
one person decide that person's state. Such a row is skipped and reported once, and two rows
that still name one person with different states give the more restrictive.
"""

from __future__ import annotations

import asyncio

from culture_chat.server.registry import Registry, Snapshot

ANN, ROOM = "ann@example.com", "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.9"
UPPER = "Ann@example.com"
APPROVED, BANNED, WRITE = "approved", "banned", "write"


def test_a_row_that_is_not_lowercase_is_skipped_in_either_order() -> None:
    for rows in (
        [(ANN, BANNED, None, None), (UPPER, APPROVED, ROOM, WRITE)],
        [(UPPER, APPROVED, ROOM, WRITE), (ANN, BANNED, None, None)],
    ):
        copy = Snapshot.of(rows)
        assert dict(copy.people) == {ANN: BANNED}
        assert dict(copy.grants) == {}
        assert copy.refused == frozenset({UPPER})


def test_a_person_named_only_in_another_case_is_not_in_the_copy() -> None:
    copy = Snapshot.of([(UPPER, APPROVED, ROOM, WRITE)])
    assert ANN not in copy.people
    assert UPPER not in copy.people


def test_two_rows_of_one_person_with_different_states_give_the_stricter() -> None:
    for rows in (
        [(ANN, APPROVED, ROOM, WRITE), (ANN, BANNED, None, None)],
        [(ANN, BANNED, None, None), (ANN, APPROVED, ROOM, WRITE)],
    ):
        assert Snapshot.of(rows).people[ANN] == BANNED
    assert Snapshot.of([(ANN, APPROVED, None), (ANN, "unknown", None)]).people[ANN] == "unknown"
    assert Snapshot.of([(ANN, "invited", None), (ANN, "removed", None)]).people[ANN] == "removed"


def test_the_registry_logs_skipped_rows_once_and_again_when_they_change() -> None:
    rows = [[(UPPER, APPROVED, None, None)]]
    logs: list[str] = []

    async def scenario() -> None:
        registry = Registry(lambda: list(rows[0]), every=0.01, log=logs.append)
        task = asyncio.create_task(registry.run())
        try:
            for _ in range(3):
                assert await registry.check()
            assert len(logs) == 1
            assert "1 row(s)" in logs[0]
            assert UPPER not in logs[0]  # an address is not written to the log
            assert not registry.approved(ANN)
            rows[0] = [(ANN, APPROVED, None, None)]
            assert await registry.check()
            assert registry.approved(ANN)
            rows[0] = [(UPPER, APPROVED, None, None), ("Ben@example.com", APPROVED, None, None)]
            assert await registry.check()
            assert len(logs) == 2
        finally:
            task.cancel()

    asyncio.run(asyncio.wait_for(scenario(), 30))
