"""The chat's Postgres schema: numbered migrations, applied once, under an advisory lock.

Run against a real Postgres 17 with pgvector (``tests/pg_support.py``); nothing is mocked.
"""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest

from culture_chat.db import SchemaError
from culture_chat.db import migrations as mig

REGISTRY_TABLES = {"people", "grants", "web_sessions", "vectors"}


def _migrated(dsn: str) -> list[str]:
    with psycopg.connect(dsn) as conn:
        applied = mig.migrate(conn)
        conn.commit()
    return applied


# -- the files on disk ------------------------------------------------------------


def test_the_shipped_migrations_are_numbered_from_0000_with_no_gap() -> None:
    shipped = mig.load()
    assert [m.version for m in shipped] == list(range(len(shipped)))
    assert shipped[0].name == "0000_schema_version"
    assert mig.CURRENT_VERSION == shipped[-1].version >= 1


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"0000_a.sql": "", "0002_c.sql": ""}, "gap"),
        ({"0000_a.sql": "", "0000_b.sql": ""}, "duplicate"),
        ({"0000_a.sql": "", "1_b.sql": ""}, "NNNN_name.sql"),
        ({"0001_a.sql": ""}, "0000"),
    ],
)
def test_a_bad_migration_directory_is_refused(tmp_path: Path, files, message) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    with pytest.raises(SchemaError, match=message):
        mig.load(tmp_path)


# -- applying them ----------------------------------------------------------------


def test_an_empty_database_gets_every_migration_once(fresh_db: str) -> None:
    assert _migrated(fresh_db) == [m.name for m in mig.load()]
    assert _migrated(fresh_db) == []  # already current: nothing runs
    with psycopg.connect(fresh_db) as conn:
        rows = conn.execute("SELECT version FROM schema_version ORDER BY version").fetchall()
        assert [r[0] for r in rows] == list(range(mig.CURRENT_VERSION + 1))
        names = {
            r[0]
            for r in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        }
    assert REGISTRY_TABLES | {"schema_version"} <= names


def test_migrate_refuses_an_autocommit_connection(fresh_db: str) -> None:
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        with pytest.raises(SchemaError, match="autocommit"):
            mig.migrate(conn)


def test_a_failing_migration_rolls_back_every_file_of_the_call(fresh_db: str) -> None:
    broken = [*mig.load(), mig.Migration(mig.CURRENT_VERSION + 1, "9999_broken", "SELECT nope")]
    with psycopg.connect(fresh_db) as conn:
        with pytest.raises(psycopg.Error):
            mig.migrate(conn, broken)
        conn.rollback()
        assert mig.schema_version(conn) is None


def test_a_newer_schema_is_refused_with_a_message(fresh_db: str) -> None:
    _migrated(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        conn.execute(
            "INSERT INTO schema_version (version, name, applied_at) VALUES (%s, %s, now())",
            (mig.CURRENT_VERSION + 1, f"{mig.CURRENT_VERSION + 1:04d}_future"),
        )
        conn.commit()
        with pytest.raises(SchemaError, match="newer"):
            mig.migrate(conn)
        with pytest.raises(SchemaError, match="newer"):
            mig.require_current(conn)


def test_a_program_that_does_not_migrate_refuses_an_older_schema(fresh_db: str) -> None:
    with psycopg.connect(fresh_db) as conn:
        with pytest.raises(SchemaError, match="not been created"):
            mig.require_current(conn)
    _migrated(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        assert mig.require_current(conn) == mig.CURRENT_VERSION
        conn.execute("DELETE FROM schema_version WHERE version = %s", (mig.CURRENT_VERSION,))
        conn.commit()
        with pytest.raises(SchemaError, match="older"):
            mig.require_current(conn)


def test_a_history_that_differs_from_the_shipped_files_is_refused(fresh_db: str) -> None:
    _migrated(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        conn.execute("UPDATE schema_version SET name = '0001_other' WHERE version = 1")
        conn.commit()
        with pytest.raises(SchemaError, match="diverged"):
            mig.migrate(conn)


# -- what the first migration holds ------------------------------------------------


def test_vectors_have_256_dimensions_keyed_by_message_and_no_similarity_index(pg_conn) -> None:
    kind = pg_conn.execute(
        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute"
        " WHERE attrelid = 'vectors'::regclass AND attname = 'embedding'"
    ).fetchone()[0]
    assert kind == "vector(256)"
    indexes = [
        r[0]
        for r in pg_conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'vectors' ORDER BY indexname"
        ).fetchall()
    ]
    assert len(indexes) == 2  # the primary key and the read by room, both btree
    assert "btree (message_id)" in indexes[0]
    assert "btree (room)" in indexes[1]
    assert not any("hnsw" in i or "ivfflat" in i for i in indexes)
    row = ("m1", "room-a", "[" + ",".join(["0.5"] * 256) + "]", "thor-embed")
    pg_conn.execute(
        "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s, %s)", row
    )
    with pytest.raises(psycopg.errors.DataException):
        pg_conn.execute(
            "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s, %s)",
            ("m2", "room-a", "[0.5,0.5]", "thor-embed"),
        )


def test_people_carry_one_of_the_five_states(pg_conn) -> None:
    for i, state in enumerate(("approved", "invited", "removed", "banned", "deleted")):
        pg_conn.execute(
            "INSERT INTO people (email, state) VALUES (%s, %s)", (f"p{i}@example.org", state)
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute("INSERT INTO people (email, state) VALUES ('x@example.org', 'maybe')")


def test_grants_and_web_sessions_belong_to_a_person(pg_conn) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        pg_conn.execute("INSERT INTO grants (email, room) VALUES ('nobody@example.org', 'r')")
    pg_conn.execute("INSERT INTO people (email, state) VALUES ('a@example.org', 'approved')")
    pg_conn.execute("INSERT INTO grants (email, room) VALUES ('a@example.org', 'room-a')")
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute("INSERT INTO grants (email, room) VALUES ('a@example.org', 'room-a')")
    pg_conn.execute(
        "INSERT INTO web_sessions (id_hash, email, ends_at)"
        " VALUES ('h1', 'a@example.org', now() + interval '7 days')"
    )
    assert pg_conn.execute("SELECT count(*) FROM web_sessions").fetchone()[0] == 1


def test_each_worker_database_is_cloned_from_the_migrated_template(pg_conn) -> None:
    assert mig.require_current(pg_conn) == mig.CURRENT_VERSION
