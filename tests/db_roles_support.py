"""A login role made for one test, a member of one of the chat's program roles (migration 0005).

The program roles carry their database's name (``<database>_web``, ``<database>_embed``); the
test reads which is which from ``program_roles``, so a worker's database (a copy of the suite's
template) uses its template's roles. The suite's Postgres trusts local connections, so the login
needs no password. Its name is drawn at random (roles belong to the whole server, which the
xdist workers share) and it is dropped at the end.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from tests.pg_support import ident

#: The programs, as ``program_roles`` names them.
WEB_ROLE = "web"
EMBED_ROLE = "embed"


def program_role(dsn: str, program: str) -> str:
    """The group role of ``program`` in ``dsn``'s database."""
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "SELECT role_name::text FROM program_roles WHERE program = %s", (program,)
        ).fetchone()
    return row[0]


@contextmanager
def login_as(admin_dsn: str, dsn: str, program: str) -> Iterator[str]:
    """The address of ``dsn``'s database for a new login role in ``program``'s group role."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    group = program_role(dsn, program)
    name = f"cc_test_{program}_{os.urandom(4).hex()}"
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f"CREATE ROLE {ident(name)} LOGIN IN ROLE {ident(group)}")
    try:
        yield make_conninfo(dsn, user=name)
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s",
                (name,),
            )
            admin.execute(f"DROP ROLE IF EXISTS {ident(name)}")


def vector_text(seed: float, dimension: int = 256) -> str:
    """A pgvector literal of ``dimension`` values (no value is a secret or a text)."""
    return "[" + ",".join(f"{seed + i / 1000:.4f}" for i in range(dimension)) + "]"
