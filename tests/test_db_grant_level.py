"""The ``level`` of a grant (migration 0003), on a real Postgres."""

from __future__ import annotations

import psycopg
import pytest

from culture_chat.db import migrations as mig
from culture_chat.db.registry import RegistryReader
from tests.person_support import ANN, BEN, add_person, grant

ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"
OTHER = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.3"
READ, WRITE, APPROVED = "read", "write", "approved"


def test_a_grant_with_no_level_is_a_write_grant(pg_conn) -> None:
    add_person(pg_conn, ANN)
    grant(pg_conn, ANN, ROOM)
    assert pg_conn.execute("SELECT level FROM grants").fetchone() == (WRITE,)


def test_only_read_and_write_are_levels(pg_conn) -> None:
    add_person(pg_conn, ANN)
    grant(pg_conn, ANN, ROOM, READ)
    with pytest.raises(psycopg.errors.CheckViolation):
        grant(pg_conn, ANN, OTHER, "admin")
    with pytest.raises(psycopg.errors.NotNullViolation):
        pg_conn.execute(
            "INSERT INTO grants (email, room, level) VALUES (%s, %s, NULL)", (ANN, ROOM)
        )


def test_the_migration_gives_every_existing_grant_write(fresh_db: str) -> None:
    shipped = mig.load()
    before = [m for m in shipped if m.name < "0003"]
    with psycopg.connect(fresh_db) as conn:
        mig.migrate(conn, before)
        conn.execute("INSERT INTO people (email, state) VALUES (%s, 'approved')", (ANN,))
        conn.execute("INSERT INTO grants (email, room) VALUES (%s, %s)", (ANN, ROOM))
        conn.commit()
        assert mig.migrate(conn, shipped) == [m.name for m in shipped if m.name >= "0003"]
        conn.commit()
        assert conn.execute("SELECT level FROM grants").fetchall() == [(WRITE,)]


def test_the_node_reads_each_grants_level(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN, state="invited")
    grant(pg_conn, ANN, ROOM, READ)
    grant(pg_conn, ANN, OTHER)
    reader = RegistryReader(pg_dsn)
    try:
        assert sorted(reader(), key=lambda r: (r[0], r[2] or "")) == [
            (ANN, APPROVED, ROOM, READ),
            (ANN, APPROVED, OTHER, WRITE),
            (BEN, "invited", None, None),
        ]
    finally:
        reader.close()
