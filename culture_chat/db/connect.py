"""Connections to the chat's Postgres: the one module of culture-chat that imports psycopg.

A program names its database with ``CULTURE_CHAT_PG_DSN`` (in a service, from an environment
file of mode 0600; never on a command line). ``open_pool`` follows culture-library's use of
psycopg-pool: one pool per process, each connection checked before it is handed out, and a
bounded wait for a free one. Pool sizes are not chosen yet (the spec leaves them open).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from culture_chat.db import DSN_ENV, DatabaseError
from culture_chat.service.redact import redact

CONNECT_TIMEOUT = 10  # seconds, for one connection attempt
POOL_TIMEOUT = 10.0  # seconds to wait for a free pooled connection


def dsn_from_env(environ: Mapping[str, str] | None = None) -> str:
    """The database address from ``CULTURE_CHAT_PG_DSN``, or an error that names it."""
    dsn = (os.environ if environ is None else environ).get(DSN_ENV, "").strip()
    if not dsn:
        raise DatabaseError(
            f"{DSN_ENV} is not set: it names the chat's Postgres database " "(docs/database.md)"
        )
    return dsn


def connect(dsn: str, *, autocommit: bool = False, **params: Any) -> psycopg.Connection:
    """One connection; a failure is a DatabaseError whose text holds no address or password.

    ``params`` are further libpq connection parameters (for example TCP keepalives).
    """
    try:
        return psycopg.connect(
            dsn, connect_timeout=CONNECT_TIMEOUT, autocommit=autocommit, **params
        )
    except psycopg.OperationalError as exc:
        why = redact(_reason(exc), _secrets(dsn))
        raise DatabaseError(f"could not connect to the chat database: {why}") from None


def split_dsn(dsn: str) -> tuple[str, dict[str, str]]:
    """``dsn`` without its password, and the libpq environment that carries the password.

    For a program that runs a libpq tool (``pg_dump``): the password goes in ``PGPASSWORD`` of
    the child, never on its command line. A DSN that cannot be parsed is returned unchanged.
    """
    try:
        info = psycopg.conninfo.conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        return dsn, {}
    password = info.pop("password", None)
    return psycopg.conninfo.make_conninfo(**info), (
        {"PGPASSWORD": str(password)} if password else {}
    )


def describe(exc: BaseException, dsn: str) -> str:
    """A failure of the chat database as one line, with no address or password in it."""
    return f"the chat database failed: {redact(_reason(exc), _secrets(dsn))}"


def _secrets(dsn: str) -> list[str]:
    """The password in ``dsn``, if it can be read, so that no error text repeats it."""
    try:
        info = psycopg.conninfo.conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        return []
    return [str(value) for key, value in info.items() if key == "password" and value]


def _reason(exc: BaseException) -> str:
    """The last line libpq gave, which says why (refused, timed out, auth) without the DSN."""
    lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
    return lines[-1] if lines else type(exc).__name__


def open_pool(dsn: str, *, min_size: int = 1, max_size: int = 4) -> ConnectionPool:
    """A pool whose connections are checked before use; close it (or use ``with``) when done."""
    return ConnectionPool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        timeout=POOL_TIMEOUT,
        check=ConnectionPool.check_connection,
        kwargs={"connect_timeout": CONNECT_TIMEOUT},
        open=True,
    )
