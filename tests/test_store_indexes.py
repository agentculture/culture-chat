"""The reads on the federation's path and the ``rooms`` query use their own indexes.

Each test runs the store's own method with SQLite's trace on, then asks SQLite for the plan of
every statement it ran: a read must search through the named index, never scan a table or
sort in a temporary b-tree, so its cost does not grow with the room's history. A store made
before these indexes existed gains them when it is opened (the schema only grows).
"""

from __future__ import annotations

import sqlite3

from culture_chat.store import Store
from culture_chat.store.schema import DDL

ADDED = ("log_scopes", "log_members", "rooms_by_okey", "scope_held_scopes", "scope_held_by_age")
ROOM = "odin.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"


def _plans(store: Store, call) -> list[str]:
    """The query plan of every statement ``call`` runs on the store, one string each."""
    ran: list[str] = []
    store._conn.set_trace_callback(ran.append)
    try:
        call()
    finally:
        store._conn.set_trace_callback(None)
    plans = []
    for sql in ran:
        if sql.lstrip().upper().startswith("SELECT"):
            rows = store._conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
            plans.append(" | ".join(r["detail"] for r in rows))
    return plans


def test_the_scope_at_a_place_is_read_through_log_scopes(tmp_path):
    with Store(tmp_path / "s.db", "thor") as store:
        plans = _plans(store, lambda: store.scope_at(ROOM, "9"))
    assert "USING INDEX log_scopes" in plans[0]


def test_membership_at_a_place_is_read_through_log_members(tmp_path):
    who = {"kind": "agent", "id": "odin-bridge"}
    with Store(tmp_path / "s.db", "thor") as store:
        plans = _plans(store, lambda: store.member_at(ROOM, who, "9"))
    assert len(plans) == 1
    assert "USING INDEX log_members" in plans[0]


def test_a_page_of_rooms_is_one_range_read_of_rooms_by_okey(tmp_path):
    with Store(tmp_path / "s.db", "thor") as store:
        plans = _plans(store, lambda: store.room_keys(None, 10))
    assert "USING INDEX rooms_by_okey" in plans[0]
    assert "TEMP B-TREE" not in plans[0]


def test_a_rooms_kept_scopes_are_read_through_scope_held_scopes(tmp_path):
    with Store(tmp_path / "s.db", "thor") as store:
        plans = _plans(store, lambda: store.held_scopes(ROOM))
    assert "USING INDEX scope_held_scopes" in plans[0]


def test_a_store_made_before_the_indexes_gains_them_when_opened(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    for stmt in DDL.split(";\n"):
        if stmt.strip() and not any(name in stmt for name in ADDED + ("scope_held_since",)):
            conn.execute(stmt)
    conn.commit()
    before = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    conn.close()
    assert not before & set(ADDED)
    with Store(path, "thor") as store:
        names = {r["name"] for r in store._conn.execute("SELECT name FROM sqlite_master")}
    assert set(ADDED) <= names
    assert "scope_held_since" in names
