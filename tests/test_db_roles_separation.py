"""Migration 0005 keeps the programs of one chat database out of every other, and trusts no role.

The program roles carry their database's name, CONNECT on a chat database is only its own
roles', so a web login made for one chat database is refused on another on the same server. A
role of that name that already exists with more rights than a group role is refused by the
migration, which then changes nothing, the role included. A program refuses to start as a role
that is more than a login of its group (``connect.check_program_role``), so a right added after
the migration is caught.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from culture_chat.db import DatabaseError
from culture_chat.db.migrations import migrate
from tests import pg_support
from tests.db_roles_support import EMBED_ROLE, WEB_ROLE, login_as, program_role
from tests.pg_support import ident


def _migrated(admin_dsn: str) -> str:
    name = f"{pg_support.DB_PREFIX}sep_{os.urandom(4).hex()}"
    dsn = pg_support.create_database(admin_dsn, name)
    with psycopg.connect(dsn) as conn:
        migrate(conn)
        conn.commit()
    return dsn


def _drop(admin_dsn: str, dsn: str) -> None:
    pg_support.drop_database(admin_dsn, conninfo_to_dict(dsn)["dbname"])


@pytest.fixture
def two(pg_admin_dsn: str) -> Iterator[tuple[str, str]]:
    first, second = _migrated(pg_admin_dsn), _migrated(pg_admin_dsn)
    try:
        yield first, second
    finally:
        _drop(pg_admin_dsn, first)
        _drop(pg_admin_dsn, second)


def _connects(dsn: str) -> bool:
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.execute("SELECT 1")
    except psycopg.OperationalError as err:
        assert "permission denied for database" in str(err)
        return False
    return True


def test_a_web_login_of_one_chat_database_is_refused_on_another(two, pg_admin_dsn) -> None:
    first, second = two
    with (
        login_as(pg_admin_dsn, first, WEB_ROLE) as web_first,
        login_as(pg_admin_dsn, first, EMBED_ROLE) as embed_first,
    ):
        user = conninfo_to_dict(web_first)["user"]
        embed_user = conninfo_to_dict(embed_first)["user"]
        assert _connects(web_first)
        assert not _connects(make_conninfo(second, user=user))
        assert not _connects(make_conninfo(second, user=embed_user))
    assert program_role(first, WEB_ROLE) != program_role(second, WEB_ROLE)


def test_no_role_but_the_chats_own_may_connect(two) -> None:
    first, _ = two
    with psycopg.connect(first, autocommit=True) as conn:
        public = conn.execute(
            "SELECT has_database_privilege('public', current_database(), 'CONNECT')"
        ).fetchone()[0]
        schema = conn.execute(
            "SELECT has_schema_privilege('public', 'public', 'CREATE')"
        ).fetchone()
    assert public is False
    assert schema[0] is False


def test_a_program_role_cannot_create_a_table(two, pg_admin_dsn) -> None:
    first, _ = two
    with login_as(pg_admin_dsn, first, EMBED_ROLE) as dsn, psycopg.connect(dsn) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE planted (x int)")


_ATTRS = (
    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, "
    "ARRAY(SELECT roleid::regrole::text FROM pg_auth_members WHERE member = r.oid ORDER BY 1) "
    "FROM pg_roles r WHERE rolname = %s"
)


WIDE = {
    "superuser": "SUPERUSER",
    "bypassrls": "BYPASSRLS",
    "createrole": "CREATEROLE",
    "createdb": "CREATEDB",
    "login": "LOGIN",
    "replication": "REPLICATION",
    "member of pg_read_all_data": "IN ROLE pg_read_all_data",
    "member of a member of pg_read_all_data": "IN ROLE {middle}",
}


@pytest.mark.parametrize("case", sorted(WIDE))
def test_a_wider_role_that_already_exists_is_refused_and_left_unchanged(
    case: str, fresh_db: str, pg_admin_dsn: str
) -> None:
    database = conninfo_to_dict(fresh_db)["dbname"]
    role, middle = f"{database}_web", f"cc_mid_{os.urandom(4).hex()}"
    with psycopg.connect(pg_admin_dsn, autocommit=True) as admin:
        admin.execute(f"CREATE ROLE {ident(middle)} NOLOGIN IN ROLE pg_read_all_data")
        option = WIDE[case].format(middle=ident(middle))
        admin.execute(f"CREATE ROLE {ident(role)} {option}")
        before = admin.execute(_ATTRS, (role,)).fetchone()
    try:
        with psycopg.connect(fresh_db) as conn:
            with pytest.raises(psycopg.errors.RaiseException) as caught:
                migrate(conn)
        with psycopg.connect(pg_admin_dsn, autocommit=True) as admin:
            after = admin.execute(_ATTRS, (role,)).fetchone()
        with psycopg.connect(fresh_db, autocommit=True) as conn:
            ledger = conn.execute("SELECT to_regclass('program_roles')").fetchone()[0]
    finally:
        with psycopg.connect(pg_admin_dsn, autocommit=True) as admin:
            admin.execute(f"DROP ROLE IF EXISTS {ident(role)}")
            admin.execute(f"DROP ROLE IF EXISTS {ident(middle)}")
    assert "more rights than a program role may hold" in str(caught.value)
    assert role in str(caught.value)
    assert after == before
    assert ledger is None  # nothing of the migration was applied


def _open_web(dsn: str) -> None:
    from culture_chat.web.sessions import Sessions

    Sessions.open(dsn).close()


def _open_embed(dsn: str) -> None:
    from culture_chat.embed.vectors import Vectors

    vectors = Vectors(dsn)
    try:
        vectors.known(["-"])
    finally:
        vectors.close()


OPEN = {WEB_ROLE: _open_web, EMBED_ROLE: _open_embed}


@pytest.mark.parametrize("program", [WEB_ROLE, EMBED_ROLE])
def test_each_program_starts_as_a_plain_login_of_its_role(program, pg_admin_dsn, pg_dsn) -> None:
    with login_as(pg_admin_dsn, pg_dsn, program) as dsn:
        OPEN[program](dsn)


@pytest.mark.parametrize("program", [WEB_ROLE, EMBED_ROLE])
def test_a_program_refuses_to_start_as_a_role_that_can_read_people(two, pg_admin_dsn, program):
    first, _ = two
    group = program_role(first, program)
    with login_as(pg_admin_dsn, first, program) as dsn:
        with psycopg.connect(first, autocommit=True) as admin:
            admin.execute(f"GRANT SELECT (email) ON people TO {ident(group)}")
        with pytest.raises(DatabaseError, match="can read people"):
            OPEN[program](dsn)


@pytest.mark.parametrize("program", [WEB_ROLE, EMBED_ROLE])
def test_a_program_refuses_a_login_in_another_role_or_a_superuser(two, pg_admin_dsn, program):
    first, _ = two
    with login_as(pg_admin_dsn, first, program) as dsn:
        user = conninfo_to_dict(dsn)["user"]
        with psycopg.connect(pg_admin_dsn, autocommit=True) as admin:
            admin.execute(f"GRANT pg_read_all_stats TO {ident(user)}")
        with pytest.raises(DatabaseError, match="no other role"):
            OPEN[program](dsn)
    with pytest.raises(DatabaseError, match="SUPERUSER"):
        OPEN[program](first)  # the suite's admin


def _named(length: int) -> str:
    return (f"{pg_support.DB_PREFIX}long{length}_" + "x" * 63)[:length]


@pytest.mark.parametrize("length", [58, 62, 63])
def test_a_database_name_too_long_for_its_role_names_is_refused_with_the_reason(
    pg_admin_dsn: str, length: int
) -> None:
    name = _named(length)
    dsn = pg_support.create_database(pg_admin_dsn, name)
    try:
        with psycopg.connect(dsn) as conn, pytest.raises(psycopg.errors.RaiseException) as refused:
            migrate(conn)
        assert "longer than 57 bytes" in str(refused.value)
    finally:
        pg_support.drop_database(pg_admin_dsn, name)


def test_a_database_name_of_57_bytes_is_migrated(pg_admin_dsn: str) -> None:
    name = _named(57)
    dsn = pg_support.create_database(pg_admin_dsn, name)
    try:
        with psycopg.connect(dsn) as conn:
            migrate(conn)
            roles = conn.execute("SELECT role_name FROM program_roles ORDER BY program").fetchall()
        assert [row[0] for row in roles] == [f"{name}_embed", f"{name}_web"]
    finally:
        pg_support.drop_database(pg_admin_dsn, name)
