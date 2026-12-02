"""Emails in the registry are lowercase (migration 0004), on a real Postgres."""

from __future__ import annotations

import psycopg
import pytest

from culture_chat.db import DatabaseError
from culture_chat.db import migrations as mig
from culture_chat.db.registry import RegistryReader
from tests.person_support import ANN, add_person, grant

ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"
UPPER = ANN.capitalize()
INSERT_PERSON = "INSERT INTO people (email, state) VALUES (%s, 'approved')"


def test_a_person_or_grant_not_lowercase_is_refused(pg_conn) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        add_person(pg_conn, UPPER)
    add_person(pg_conn, ANN)
    with pytest.raises(psycopg.errors.CheckViolation):  # checked before the foreign key
        grant(pg_conn, UPPER, ROOM)


def _before_0004(conn) -> list[mig.Migration]:
    shipped = mig.load()
    mig.migrate(conn, [m for m in shipped if m.name < "0004"])
    return shipped


def test_the_migration_fails_naming_the_count_and_changes_nothing(fresh_db: str) -> None:
    with psycopg.connect(fresh_db) as conn:
        shipped = _before_0004(conn)
        for email in (ANN, UPPER, "BEN@example.com"):
            conn.execute(INSERT_PERSON, (email,))
        conn.execute("INSERT INTO grants (email, room) VALUES (%s, %s)", (UPPER, ROOM))
        conn.commit()
        with pytest.raises(psycopg.errors.RaiseException) as caught:
            mig.migrate(conn, shipped)
        conn.rollback()
        text = str(caught.value)
        assert "2 row(s) of people and 1 row(s) of grants" in text
        assert "docs/database.md" in text
        rows = conn.execute("SELECT email FROM people ORDER BY email").fetchall()
        assert sorted(r[0] for r in rows) == sorted([ANN, UPPER, "BEN@example.com"])
        assert mig.schema_version(conn) == 3


def test_the_node_says_why_it_cannot_migrate(fresh_db: str) -> None:
    with psycopg.connect(fresh_db) as conn:
        _before_0004(conn)
        conn.execute(INSERT_PERSON, (UPPER,))
        conn.commit()
    reader = RegistryReader(fresh_db)
    try:
        with pytest.raises(DatabaseError) as caught:
            reader()
    finally:
        reader.close()
    assert "1 row(s) of people and 0 row(s) of grants" in str(caught.value)


def test_a_clean_database_takes_the_migration(fresh_db: str) -> None:
    with psycopg.connect(fresh_db) as conn:
        shipped = _before_0004(conn)
        conn.execute(INSERT_PERSON, (ANN,))
        conn.commit()
        assert mig.migrate(conn, shipped) == [m.name for m in shipped if m.name >= "0004"]
        conn.commit()
        assert mig.schema_version(conn) == mig.CURRENT_VERSION
