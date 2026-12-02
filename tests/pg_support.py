"""Postgres for the test suite: the admin check, databases made and dropped, and a reset.

The suite needs a Postgres 17 with pgvector, named by ``CULTURE_CHAT_TEST_PG_DSN`` (its role
must be allowed to ``CREATE DATABASE``). ``scripts/test-postgres.py`` starts a throwaway one;
CI runs a service container (``docs/database.md``). Isolation:

* the controller process builds one migrated *template* database per run;
* each xdist worker clones it into its own database and drops it at the end;
* a test that asks for ``pg_conn`` starts from empty tables (the migration ledger is kept);
* a test that needs an empty database (the migration tests) makes its own with ``fresh_db``.

With no reachable Postgres the run stops before collection with one error naming the
variable; no test is ever skipped for lack of a database.
"""

from __future__ import annotations

import os
import uuid

import pytest

TEST_DSN_ENV = "CULTURE_CHAT_TEST_PG_DSN"
RUN_UID_ENV = "CULTURE_CHAT_TEST_RUN_UID"
DB_PREFIX = "culture_chat_test_"

NO_PG = (
    f"no reachable Postgres for the test suite: set {TEST_DSN_ENV} to the address of a "
    "Postgres 17 with pgvector whose role may CREATE DATABASE, for example "
    "postgresql://postgres@127.0.0.1:55432/postgres, or run "
    "`uv run python scripts/test-postgres.py -n auto`, which starts a throwaway container "
    "(docs/database.md)."
)


def ident(name: str) -> str:
    """Quote an SQL identifier (test databases are named by the suite, never by input)."""
    return '"' + name.replace('"', '""') + '"'


def with_dbname(dsn: str, dbname: str) -> str:
    from psycopg.conninfo import make_conninfo

    return make_conninfo(dsn, dbname=dbname)


def check_admin(dsn: str | None) -> str:
    """Return a usable admin address or raise the one clear UsageError."""
    if not dsn:
        raise pytest.UsageError(NO_PG)
    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as conn:
            conn.execute("SELECT 1")
    except psycopg.Error as exc:
        raise pytest.UsageError(f"{NO_PG} ({TEST_DSN_ENV} could not connect: {exc})") from exc
    return dsn


def run_uid() -> str:
    """One id per run, fixed in the controller before xdist starts the workers."""
    return os.environ.setdefault(RUN_UID_ENV, uuid.uuid4().hex[:12])


def create_database(admin_dsn: str, name: str, template: str | None = None) -> str:
    import psycopg

    sql = f"CREATE DATABASE {ident(name)}"
    if template is not None:
        sql += f" TEMPLATE {ident(template)}"
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql)
    return with_dbname(admin_dsn, name)


def drop_database(admin_dsn: str, name: str) -> None:
    import psycopg

    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {ident(name)} WITH (FORCE)")


def build_template(admin_dsn: str, name: str) -> str:
    """Create database ``name`` and apply the shipped migrations to it."""
    import psycopg

    from culture_chat.db.migrations import migrate

    dsn = create_database(admin_dsn, name)
    with psycopg.connect(dsn) as conn:
        migrate(conn)
        conn.commit()
    return dsn


def tables(conn) -> list[str]:
    rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
    return sorted(r[0] for r in rows)


def reset_database(conn, keep: tuple[str, ...] = ("schema_version", "program_roles")) -> None:
    """Empty every public table but the migration ledger and the program roles it names."""
    names = [t for t in tables(conn) if t not in keep]
    if names:
        conn.execute(f"TRUNCATE {', '.join(ident(t) for t in names)} RESTART IDENTITY CASCADE")
