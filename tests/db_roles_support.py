"""A login role made for one test, a member of one of the chat's program roles (migration 0005).

The suite's Postgres trusts local connections, so the role needs no password. Its name is drawn
at random (roles belong to the whole server, which the xdist workers share) and it is dropped at
the end.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from tests.pg_support import ident

WEB_ROLE = "culture_chat_web"
EMBED_ROLE = "culture_chat_embed"


@contextmanager
def login_as(admin_dsn: str, dsn: str, group: str) -> Iterator[str]:
    """The address of ``dsn``'s database for a new login role that is a member of ``group``."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    name = f"cc_test_{group.rsplit('_', 1)[-1]}_{os.urandom(4).hex()}"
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
