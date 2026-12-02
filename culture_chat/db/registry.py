"""The node's read of people and grants from Postgres, run off the event loop.

:class:`RegistryReader` is the function :class:`culture_chat.server.registry.Registry` calls
in its own thread. It keeps one connection; the first use migrates the schema under the
advisory lock (the node is the program that migrates, ``docs/database.md``), and every call
reads the whole registry in one statement, so people and grants come from one snapshot. Any
failure closes the connection (the next call opens a new one) and is raised as a
:class:`~culture_chat.db.DatabaseError` whose text holds no address or password.

This module never imports psycopg; ``connect`` does. :class:`GrantWriter` is the node's one
write: the grant of a room's creator.
"""

from __future__ import annotations

import threading
from typing import Any

from culture_chat.db import DatabaseError

#: One row per person and grant; a person with no grant has one row with a NULL room and level.
READ_SQL = (
    "SELECT p.email, p.state, g.room, g.level FROM people p "
    "LEFT JOIN grants g ON g.email = p.email ORDER BY p.email"
)

#: TCP keepalives, so a connection to a host that went away fails in about 20 seconds
#: instead of when the kernel gives up (the 10-minute rule does not depend on it).
KEEPALIVES = {
    "keepalives": 1,
    "keepalives_idle": 5,
    "keepalives_interval": 5,
    "keepalives_count": 3,
}


class RegistryReader:
    """Read people and grants over one kept connection; call from one thread at a time."""

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conn: Any = None

    def __call__(self) -> list[tuple[str, str, str | None, str | None]]:
        from culture_chat.db.connect import describe

        try:
            if self._conn is None or self._conn.closed:
                self._conn = self._open()
            return [(r[0], r[1], r[2], r[3]) for r in self._conn.execute(READ_SQL).fetchall()]
        except DatabaseError:
            self.close()
            raise
        except Exception as exc:  # any driver error: a lost connection, a missing table
            self.close()
            raise DatabaseError(describe(exc, self._dsn)) from None

    def _open(self) -> Any:
        from culture_chat.db.connect import connect
        from culture_chat.db.migrations import migrate

        conn = connect(self._dsn, **KEEPALIVES)
        try:
            migrate(conn)
            conn.commit()
            conn.autocommit = True  # each read sees the latest committed registry
        except BaseException:
            conn.close()
            raise
        return conn

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            # Closing a broken connection may fail; it is gone either way.
            try:
                conn.close()
            except Exception:  # nosec B110
                pass


#: One grant for a room's creator, at level ``write``; the row may already be there (a retry,
#: or an operator, whose level then stands).
GRANT_SQL = (
    "INSERT INTO grants (email, room, level) VALUES (%s, %s, 'write') ON CONFLICT DO NOTHING"
)


class GrantWriter:
    """Write the grant of a room's creator over a connection of its own, off the event loop.

    The node's one write to the registry: a person cannot hold a grant for a room before the
    room exists, so the node records it (``culture_chat.server.registry``). Called from the
    threads the registry starts, one call at a time (a lock); the reader's connection is not
    shared. Any failure closes the connection and is raised as a
    :class:`~culture_chat.db.DatabaseError` whose text holds no address or password.
    """

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conn: Any = None
        self._lock = threading.Lock()

    def __call__(self, email: str, room: str) -> None:
        from culture_chat.db.connect import connect, describe

        with self._lock:
            try:
                if self._conn is None or self._conn.closed:
                    self._conn = connect(self._dsn, autocommit=True, **KEEPALIVES)
                self._conn.execute(GRANT_SQL, (email.lower(), room))
            except DatabaseError:
                self.close()
                raise
            except Exception as exc:  # a lost connection, a person no longer in the table
                self.close()
                raise DatabaseError(describe(exc, self._dsn)) from None

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # nosec B110
                pass
