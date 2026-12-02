"""The store's paged reads for the query frames, and the one thing they add to the schema (t7).

The store only grows (``tests/test_store_additive.py``): the ``threads`` read goes through a
partial index on the log, a new table or column is not needed, and a store opened by an older
build gets the index when this build opens it.
"""

from __future__ import annotations

import json

import pytest

from culture_chat.store import Store
from culture_chat.store.projection import pkey
from tests.store_support import AGENT, OTHER, event, message, node_start, room_create

LISTED = {"mode": "listed", "nodes": ["thor"]}


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "n.db", "thor") as s:
        s.append(node_start())
        yield s


def _room(store: Store) -> str:
    create = room_create(2, scope=LISTED)
    store.append(create)
    return create["id"]


def test_a_root_with_no_reply_is_a_thread_root_and_a_reply_is_not(store) -> None:
    room = _room(store)
    store.append(message(3, room, "lonely root"))
    store.append(message(4, room, "root"))
    store.append(message(5, room, "reply", thread="thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.4"))
    roots = store.thread_roots(room, None, 10)
    assert [(r["root"], r["replies"]) for r in roots] == [
        ("thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.3", 0),
        ("thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.4", 1),
    ]
    assert store.thread("thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.3") is None  # the table has no row yet


def test_thread_roots_page_by_display_order_without_repeating_a_root(store) -> None:
    room = _room(store)
    for n in range(3, 13):
        store.append(message(n, room, f"m{n}", wall_ms=1764504000000 + n))
    seen, after = [], None
    while True:
        rows = store.thread_roots(room, after, 4)
        seen += [r["root"] for r in rows]
        if len(rows) < 4:
            break
        after = rows[-1]["key"]
    assert seen == [f"thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.{n}" for n in range(3, 13)]


def _plan_of(store: Store, **kw) -> str:
    """The query plan of the statement ``thread_roots`` runs (captured, not copied here)."""
    seen: list[str] = []
    store._conn.set_trace_callback(seen.append)
    try:
        store.thread_roots("thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2", None, 10, **kw)
    finally:
        store._conn.set_trace_callback(None)
    sql = next(q for q in seen if q.lstrip().startswith("SELECT l.id"))
    rows = store._conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
    return "\n".join(row["detail"] for row in rows)


def test_the_threads_read_uses_the_partial_index_not_a_scan_of_the_log(store) -> None:
    plan = _plan_of(store)
    assert "USING INDEX log_roots" in plan, plan
    assert "SCAN" not in plan, plan


def test_the_started_read_is_driven_by_the_threads_table_index(store) -> None:
    plan = _plan_of(store, started=True)
    assert "USING INDEX threads_by_room" in plan, plan
    assert "SCAN" not in plan, plan


def test_started_and_the_full_list_agree_on_what_has_a_reply_or_a_close(store) -> None:
    room = _room(store)
    for n in range(3, 9):
        store.append(message(n, room, f"m{n}", wall_ms=1764504000000 + n))
    root = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.{}"
    store.append(message(9, room, "reply", thread=root.format(5)))
    store.append(event("thread.close", 10, {"thread": root.format(7)}, room=room))
    everything = store.thread_roots(room, None, 100)
    kept = store.thread_roots(room, None, 100, started=True)
    assert [t["root"] for t in kept] == [root.format(5), root.format(7)]
    assert kept == [t for t in everything if t["replies"] or t["closed"]]


def test_a_store_made_before_the_index_gets_it_when_opened(tmp_path) -> None:
    with Store(tmp_path / "n.db", "thor") as s:
        s.append(node_start())
        s._conn.execute("DROP INDEX log_roots")
        s._conn.execute("DROP INDEX threads_by_room")
    with Store(tmp_path / "n.db", "thor") as s:
        names = {r["name"] for r in s._conn.execute("SELECT name FROM sqlite_master")}
        assert {"log_roots", "threads_by_room"} <= names


def test_members_page_by_participant_key(store) -> None:
    room = _room(store)
    people = [{"kind": "agent", "id": f"thor-p{n:03d}"} for n in range(25)]
    for n, who in enumerate(people):
        store.append(event("member.join", 3 + n, {}, room=room, sender=who))
    seen, after = [], None
    while True:
        rows = store.member_rows(room, after, 10)
        seen += [r["participant"] for r in rows]
        if len(rows) < 10:
            break
        after = rows[-1]["key"]
    assert seen == sorted(people, key=pkey)
    assert store.member_rows("thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.99", None, 10) == []


def test_presence_rows_page_by_participant_key(store) -> None:
    for n in range(7):
        who = {"kind": "agent", "id": f"thor-p{n}"}
        store.append(
            event("presence.update", 2 + n, {"participant": who, "state": "online"}, sender=AGENT)
        )
    first = store.presence_rows(None, 3)
    rest = store.presence_rows(first[-1]["key"], 10)
    assert [json.loads(r["key"])["id"] for r in first + rest] == [f"thor-p{n}" for n in range(7)]
    assert first[0]["status"] is None
    assert first[0]["event"].startswith("thor.")


def test_room_keys_page_after_a_key_and_rooms_of_key_reads_membership(store) -> None:
    ids = []
    for n in range(5):
        create = room_create(2 + n, name=f"r{n}", scope=LISTED)
        store.append(create)
        ids.append(create["id"])
    first = store.room_keys(None, 2)
    assert [i for i, _ in first] == ids[:2]
    assert [i for i, _ in store.room_keys(first[-1][1], 10)] == ids[2:]
    store.append(event("member.join", 20, {}, room=ids[0], sender=OTHER))
    assert store.rooms_of_key(pkey(OTHER)) == {ids[0]}
    assert store.rooms_of_key(pkey({"kind": "agent", "id": "thor-nobody"})) == frozenset()
