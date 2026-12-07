"""Browser sessions: a random id in the cookie, only its hash in Postgres (``web_sessions``).

Design record Decision 3: a session is refused after 7 days without a request (idle) or 30 days
after it was made (in all), and removed at sign-out. Times are the database's own clock
(``now()``), so every program that reads the table agrees on them. A refused session's row is
deleted when it is found expired, and a sweep removes the rest.

Every call runs in a worker thread (``asyncio.to_thread``), never on the event loop, through the
pool of ``culture_chat/db/connect.py`` (the only module that imports psycopg). Besides this
table the web program only reads ``vectors`` (``vectors.py``), as its database role allows.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from dataclasses import dataclass
from typing import Any

IDLE_DAYS = 7
TOTAL_DAYS = 30
TOTAL_SECONDS = TOTAL_DAYS * 24 * 3600
#: The most live sessions one person holds; a new one past it ends the oldest.
MAX_PER_PERSON = 20

#: The SQL is written out (7 and 30 days, as IDLE_DAYS and TOTAL_DAYS say); nothing is formatted
#: into it, and every value is a parameter.
_CREATE = (
    "INSERT INTO web_sessions (id_hash, email, created_at, last_seen_at, ends_at) "
    "VALUES (%s, %s, now(), now(), now() + interval '30 days')"
)
#: The person's sessions past the newest MAX_PER_PERSON (20), removed after a new one is made.
_TRIM = (
    "DELETE FROM web_sessions WHERE email = %s AND id_hash NOT IN ("
    "SELECT id_hash FROM web_sessions WHERE email = %s "
    "ORDER BY created_at DESC, id_hash LIMIT %s) RETURNING id_hash"
)
_DROP_EXPIRED = (
    "DELETE FROM web_sessions WHERE id_hash = %s "
    "AND (ends_at <= now() OR last_seen_at <= now() - interval '7 days') RETURNING 1"
)
_SEEN = (
    "UPDATE web_sessions SET last_seen_at = now() WHERE id_hash = %s "
    "RETURNING email, extract(epoch FROM ends_at - now())"
)
_END = "DELETE FROM web_sessions WHERE id_hash = %s"
_SWEEP = (
    "DELETE FROM web_sessions "
    "WHERE ends_at <= now() OR last_seen_at <= now() - interval '7 days'"
)


def hash_id(session_id: str) -> str:
    """What is stored for a session id: its SHA-256, in hex."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def new_id() -> str:
    """A new session id: 32 random bytes, URL-safe (43 characters)."""
    return secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Session:
    id_hash: str
    email: str
    #: Seconds until the session ends in all (the 30 days), read at the lookup.
    seconds_left: float


class Sessions:
    """The ``web_sessions`` table, through a connection pool used from worker threads."""

    def __init__(self, pool: Any):
        self._pool = pool

    @classmethod
    def open(cls, dsn: str) -> Sessions:
        """Connect, refuse a schema this release does not know and a role that is more than a
        login of the web role (``connect.check_program_role``), and keep a small pool."""
        from culture_chat.db.connect import QuickPool, check_program_role, connect, open_pool
        from culture_chat.db.migrations import require_current

        with connect(dsn) as conn:
            require_current(conn)
            check_program_role(conn, "web")
        return cls(QuickPool(dsn, open_pool(dsn, min_size=1, max_size=4, check=False)))

    @property
    def pool(self) -> Any:
        """The program's one pool; ``vectors.VectorReader`` reads through it too."""
        return self._pool

    def close(self) -> None:
        self._pool.close()

    def _run(self, sql: str, params: tuple, *, fetch: bool) -> list[tuple]:
        with self._pool.connection() as conn:
            cur = conn.execute(sql, params)
            return cur.fetchall() if fetch else []

    def _lookup(self, id_hash: str) -> Session | None:
        with self._pool.connection() as conn:
            if conn.execute(_DROP_EXPIRED, (id_hash,)).fetchall():
                return None
            row = conn.execute(_SEEN, (id_hash,)).fetchone()
        return Session(id_hash, row[0], float(row[1])) if row else None

    def _create(self, id_hash: str, email: str) -> list[str]:
        with self._pool.connection() as conn:
            conn.execute(_CREATE, (id_hash, email))
            ended = conn.execute(_TRIM, (email, email, MAX_PER_PERSON)).fetchall()
        return [row[0] for row in ended]

    async def create(self, email: str) -> tuple[str, list[str]]:
        """A new session for ``email``: the id to put in the cookie (never stored), and the
        hashes of the person's oldest sessions it ended (past :data:`MAX_PER_PERSON`)."""
        session_id = new_id()
        ended = await asyncio.to_thread(self._create, hash_id(session_id), email)
        return session_id, ended

    async def lookup(self, session_id: str) -> Session | None:
        """The live session for a cookie's id, marked seen now; ``None`` (and the row removed)
        when it is unknown, idle for 7 days or older than 30."""
        return await asyncio.to_thread(self._lookup, hash_id(session_id))

    async def end(self, id_hash: str) -> None:
        await asyncio.to_thread(self._run, _END, (id_hash,), fetch=False)

    async def sweep(self) -> None:
        """Remove every expired session (run now and then; lookups remove their own)."""
        await asyncio.to_thread(self._run, _SWEEP, (), fetch=False)
