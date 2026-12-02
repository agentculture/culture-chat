"""The ``rooms`` query of a person walks the person's granted rooms, not every room (t7).

The answer must be the one the scan of every room gives: the same rooms, in the same order,
with the same ``next`` cursor on every page. Checked here against the scan itself, on a
store whose display order differs from the order of the ids, with grants at both levels, a
grant for a room this node does not hold, a room the node added for its creator, and rooms
the person may not see.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from culture_chat.server import access, queries
from culture_chat.server.registry import Registry, Snapshot
from culture_chat.store import Store
from tests.store_support import EPOCH_B, node_start, room_create

ANN = "ann@example.com"
ROOMS = 23
DB = "n.db"


def _store(path) -> tuple[Store, list[str]]:
    store = Store(path, "thor")
    store.append(node_start())
    ids = []
    for seq in range(2, ROOMS + 2):
        # display order (wall_ms) runs against the order of the ids, and two rooms share a ms
        node, epoch = ("atlas", EPOCH_B) if seq % 5 == 0 else ("thor", None)
        kw = {"node": node, "epoch": epoch} if epoch else {}
        event = room_create(seq, f"room-{seq}", wall_ms=1764504000000 - (seq // 2), **kw)
        store.append(event)
        ids.append(event["id"])
    return store, ids


def _session(store: Store, ids: list[str]) -> SimpleNamespace:
    seen = ids[::2]  # every other room, by id
    rows = [(ANN, "approved", room, "read" if i % 3 else "write") for i, room in enumerate(seen)]
    rows.append((ANN, "approved", "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YZ.9", "write"))  # not held
    registry = Registry(lambda: [])
    registry.copy = Snapshot.of(rows)
    registry.expect(ANN, ids[1])  # a room the node added for its creator
    session = SimpleNamespace(
        guest=False,
        embed=False,
        compactor=False,
        person=ANN,
        owner=None,
        participant={"kind": "person", "email": ANN},
        server=SimpleNamespace(registry=registry, guests=None),
        store=store,
    )
    session.reach = access.reach(session)
    return session


def _all_pages(session, limit: int) -> list[tuple[list, str | None]]:
    found, after = [], None
    while True:
        frame = {"frame": "rooms", "limit": limit, **({"after": after} if after else {})}
        page = asyncio.run(queries.answer(session, frame))
        found.append((page["rooms"], page.get("next")))
        after = page.get("next")
        if after is None:
            return found


@pytest.mark.parametrize("limit", [1, 2, 5, 200])
def test_the_granted_walk_answers_exactly_as_the_scan(tmp_path, monkeypatch, limit) -> None:
    store, ids = _store(tmp_path / DB)
    try:
        session = _session(store, ids)
        walked = _all_pages(session, limit)
        with monkeypatch.context() as patch:
            patch.setattr(access, "granted", lambda _session: None)  # the old path: the scan
            scanned = _all_pages(session, limit)
        assert walked == scanned
        assert len([r for page, _ in walked for r in page]) == len(ids[::2]) + 1
    finally:
        store.close()


def test_a_person_with_few_grants_never_scans_every_room(tmp_path, monkeypatch) -> None:
    store, ids = _store(tmp_path / DB)
    try:
        session = _session(store, ids)
        scans: list = []
        real = store.room_keys
        monkeypatch.setattr(store, "room_keys", lambda *a: scans.append(a) or real(*a))
        _all_pages(session, 3)
        assert scans == []
        session.person, session.participant = None, {"kind": "agent", "id": "thor-alice"}
        session.reach = None  # an agent with no owner: every room's rules, the scan
        _all_pages(session, 3)
        assert scans
    finally:
        store.close()


def test_a_personal_agent_whose_owner_mark_is_unusable_is_told_of_no_room(tmp_path) -> None:
    from culture_chat.server.accounts import UNUSABLE_OWNER

    store, ids = _store(tmp_path / DB)
    try:
        session = _session(store, ids)
        session.person = None
        session.owner = UNUSABLE_OWNER
        session.participant = {"kind": "agent", "id": "thor-annbot"}
        session.reach = access.reach(session)
        assert access.granted(session) == set()
        assert _all_pages(session, 5) == [([], None)]
    finally:
        store.close()
