"""The store only grows: what 0.12.3 wrote and reads stays as it was (docs/service.md).

A roll back to a 0.12 build starts on the store a newer build has used, because a newer build
only adds. This test is the rule that keeps it so: it holds 0.12.3's tables and columns as
they were and fails when a change removes, retypes or constrains one, or adds a column
0.12.3's inserts would not fill. A change that must break this needs a new schema version, a
copy of the store before the upgrade, and a restore on roll back, decided with the owner.
"""

from __future__ import annotations

import sqlite3

from culture_chat.store.schema import DDL, SCHEMA_VERSION

# (name, type, not null, primary key position) per column, as 0.12.3's schema made them.
RELEASED_0_12_3 = {
    "audit": [("n", "INTEGER", 0, 1), ("id", "TEXT", 1, 0), ("kept_digest", "TEXT", 1, 0),
              ("offered_digest", "TEXT", 1, 0), ("seen_ms", "INTEGER", 1, 0)],
    "clock": [("only", "INTEGER", 0, 1), ("wall_ms", "INTEGER", 1, 0),
              ("logical", "INTEGER", 1, 0)],
    "cursors": [("neighbour", "TEXT", 0, 1), ("position", "INTEGER", 1, 0),
                ("event_id", "TEXT", 1, 0)],
    "epochs": [("epoch", "TEXT", 0, 1), ("opened_ms", "INTEGER", 1, 0)],
    "log": [("position", "INTEGER", 0, 1), ("id", "TEXT", 1, 0), ("digest", "TEXT", 1, 0),
            ("type", "TEXT", 1, 0), ("room", "TEXT", 0, 0), ("thread", "TEXT", 0, 0),
            ("okey", "TEXT", 1, 0), ("raw", "TEXT", 1, 0)],
    "members": [("room", "TEXT", 1, 1), ("participant", "TEXT", 1, 2), ("state", "TEXT", 1, 0),
                ("okey", "TEXT", 1, 0)],
    "meta": [("key", "TEXT", 0, 1), ("value", "TEXT", 1, 0)],
    "presence": [("participant", "TEXT", 0, 1), ("state", "TEXT", 1, 0),
                 ("status", "TEXT", 0, 0), ("event_id", "TEXT", 1, 0), ("okey", "TEXT", 1, 0)],
    "requests": [("participant", "TEXT", 1, 1), ("request", "TEXT", 1, 2),
                 ("event_id", "TEXT", 1, 0), ("created_ms", "INTEGER", 1, 0)],
    "room_fields": [("room", "TEXT", 1, 1), ("field", "TEXT", 1, 2), ("value", "TEXT", 1, 0),
                    ("okey", "TEXT", 1, 0)],
    "rooms": [("id", "TEXT", 0, 1), ("name", "TEXT", 1, 0), ("home", "TEXT", 1, 0),
              ("owner", "TEXT", 1, 0), ("irc_channel", "TEXT", 0, 0), ("okey", "TEXT", 1, 0)],
    "threads": [("id", "TEXT", 0, 1), ("room", "TEXT", 1, 0), ("replies", "INTEGER", 1, 0),
                ("closed_okey", "TEXT", 0, 0), ("closed_event", "TEXT", 0, 0),
                ("closed_reason", "TEXT", 0, 0)],
}  # fmt: skip
RELEASED_INDEXES = {"log_room_order", "log_thread_order", "rooms_by_name"}


def _current() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    for stmt in DDL.split(";\n"):
        if stmt.strip():
            conn.execute(stmt)
    return conn


def test_the_schema_version_stays_1_so_0_12_opens_the_store() -> None:
    assert SCHEMA_VERSION == 1


def test_every_table_and_column_0_12_3_has_is_still_there_unchanged() -> None:
    conn = _current()
    for table, released in RELEASED_0_12_3.items():
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        now = {r[1]: (r[1], r[2], r[3], r[5]) for r in rows}
        for column in released:
            assert now.get(column[0]) == column, f"{table}.{column[0]} changed or is gone"


def test_a_column_added_to_a_released_table_may_be_left_out_of_an_insert() -> None:
    conn = _current()
    for table, released in RELEASED_0_12_3.items():
        known = {c[0] for c in released}
        for _, name, _, notnull, default, pk in conn.execute(f"PRAGMA table_info({table})"):
            if name not in known:
                assert not notnull or default is not None, f"{table}.{name} needs a value"
                assert not pk, f"{table}.{name} cannot be a key"


def test_the_released_indexes_are_kept() -> None:
    names = {r[0] for r in _current().execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert RELEASED_INDEXES <= names
