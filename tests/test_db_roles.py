"""Migration 0005: the web program's and the embed program's database roles and their rights.

The web role reads vectors, keeps its own sessions and reads the migration ledger; it is refused
on people, grants and consents. The embed role writes vectors (and reads which message ids have
one) and nothing else. Each test connects as a login role that is a member of the program role,
as the operator's would be (docs/database.md, "The programs' roles").
"""

from __future__ import annotations

import psycopg
import pytest

from culture_chat.db.migrations import require_current
from tests.db_roles_support import EMBED_ROLE, WEB_ROLE, login_as, vector_text

REFUSED = psycopg.errors.InsufficientPrivilege


@pytest.fixture
def web_dsn(pg_admin_dsn: str, pg_dsn: str, pg_conn):
    with login_as(pg_admin_dsn, pg_dsn, WEB_ROLE) as dsn:
        yield dsn


@pytest.fixture
def embed_dsn(pg_admin_dsn: str, pg_dsn: str, pg_conn):
    with login_as(pg_admin_dsn, pg_dsn, EMBED_ROLE) as dsn:
        yield dsn


def _refused(dsn: str, sql: str, params: tuple = ()) -> bool:
    with psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute(sql, params)
        except REFUSED:
            return True
    return False


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT email FROM people",
        "SELECT email, room FROM grants",
        "SELECT email FROM consents",
        "INSERT INTO people (email, state) VALUES ('eve@example.com', 'approved')",
        "INSERT INTO grants (email, room) VALUES ('ann@example.com', 'thor.e.1')",
        "UPDATE grants SET level = 'write'",
        "DELETE FROM people",
    ],
)
def test_the_web_role_is_refused_on_people_grants_and_consents(web_dsn: str, sql: str) -> None:
    assert _refused(web_dsn, sql)


def test_the_web_role_reads_vectors_but_never_writes_them(web_dsn: str, pg_conn) -> None:
    pg_conn.execute(
        "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s, %s)",
        ("thor.e.5", "thor.e.1", vector_text(0.1), "gemma2-embed"),
    )
    with psycopg.connect(web_dsn, autocommit=True) as conn:
        rows = conn.execute("SELECT message_id FROM vectors WHERE room = 'thor.e.1'").fetchall()
    assert rows == [("thor.e.5",)]
    assert _refused(web_dsn, "DELETE FROM vectors")
    assert _refused(
        web_dsn,
        "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s, %s)",
        ("thor.e.6", "thor.e.1", vector_text(0.2), "gemma2-embed"),
    )


def test_the_web_role_keeps_its_own_sessions_and_reads_the_ledger(web_dsn: str, pg_conn) -> None:
    pg_conn.execute("INSERT INTO people (email, state) VALUES ('ann@example.com', 'approved')")
    with psycopg.connect(web_dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO web_sessions (id_hash, email, ends_at) "
            "VALUES ('h1', 'ann@example.com', now() + interval '1 day')"
        )
        conn.execute("UPDATE web_sessions SET last_seen_at = now() WHERE id_hash = 'h1'")
        seen = conn.execute("SELECT email FROM web_sessions").fetchall()
        conn.execute("DELETE FROM web_sessions WHERE id_hash = 'h1'")
        version = require_current(conn)
    assert seen == [("ann@example.com",)]
    assert version >= 5


def test_the_embed_role_writes_vectors_and_reads_only_their_ids(embed_dsn: str, pg_conn) -> None:
    with psycopg.connect(embed_dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (message_id) DO NOTHING",
            ("thor.e.7", "thor.e.1", vector_text(0.3), "gemma2-embed"),
        )
        ids = conn.execute("SELECT message_id FROM vectors").fetchall()
        version = require_current(conn)
    assert ids == [("thor.e.7",)]
    assert version >= 5
    assert pg_conn.execute("SELECT count(*) FROM vectors").fetchone()[0] == 1


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT embedding FROM vectors",
        "UPDATE vectors SET model = 'other'",
        "DELETE FROM vectors",
        "SELECT email FROM people",
        "SELECT email FROM grants",
        "SELECT id_hash FROM web_sessions",
        "SELECT email FROM consents",
    ],
)
def test_the_embed_role_is_refused_everything_else(embed_dsn: str, sql: str) -> None:
    assert _refused(embed_dsn, sql)


def test_migrating_again_with_the_roles_present_changes_nothing(fresh_db: str) -> None:
    from psycopg.conninfo import conninfo_to_dict

    from culture_chat.db.migrations import migrate

    with psycopg.connect(fresh_db) as conn:
        first = migrate(conn)
        conn.commit()
    with psycopg.connect(fresh_db) as conn:
        again = migrate(conn)
        conn.commit()
        named = conn.execute(
            "SELECT program, role_name::text FROM program_roles ORDER BY 1"
        ).fetchall()
        made = conn.execute(
            "SELECT rolname::text FROM pg_roles WHERE rolname = ANY(%s) ORDER BY 1",
            ([role for _, role in named],),
        ).fetchall()
    database = conninfo_to_dict(fresh_db)["dbname"]
    assert "0005_program_roles" in first
    assert again == []
    assert named == [("embed", f"{database}_embed"), ("web", f"{database}_web")]
    assert made == [(f"{database}_embed",), (f"{database}_web",)]
