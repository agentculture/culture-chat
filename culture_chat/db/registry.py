"""The node's read of people and grants from Postgres, run off the event loop.

:class:`RegistryReader` is the function :class:`culture_chat.server.registry.Registry` calls
in its own thread. It keeps one connection; the first use migrates the schema under the
advisory lock (the node is the program that migrates, ``docs/database.md``), and every call
reads the whole registry in one statement, so people and grants come from one snapshot. Any
failure closes the connection (the next call opens a new one) and is raised as a
:class:`~culture_chat.db.DatabaseError` whose text holds no address or password.

This module never imports psycopg; ``connect`` does. :class:`GrantWriter` is the node's one
write: the grant of a room's creator. Both connections carry a statement and a lock timeout
(``connect.limit_waits``), so a read or a write that would hang fails instead.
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
        from culture_chat.db.connect import connect, limit_waits
        from culture_chat.db.migrations import migrate

        conn = connect(self._dsn, **KEEPALIVES)
        try:
            migrate(conn)
            conn.commit()
            conn.autocommit = True  # each read sees the latest committed registry
            limit_waits(conn)  # after the migration, which may wait for another program's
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


#: One grant for a room's creator, at level ``write``, only while the person is approved; the
#: row may already be there (a retry, or an operator, whose level then stands). A person the
#: operator removed, banned or deleted before the write landed gets no row: the node's next
#: read then shows the person not approved, and the node drops the grant it held.
GRANT_SQL = (
    "INSERT INTO grants (email, room, level) SELECT p.email, %s, 'write' FROM people p "
    "WHERE p.email = %s AND p.state = 'approved' ON CONFLICT DO NOTHING"
)


class GrantRefused(DatabaseError):
    """The database refused the grant for good (an integrity error): trying again cannot help."""

    #: Read by ``culture_chat.server.registry``, which does not retry such a write.
    permanent = True


class GrantWriter:
    """Write the grant of a room's creator over a connection of its own, off the event loop.

    The node's one write to the registry: a person cannot hold a grant for a room before the
    room exists, so the node records it (``culture_chat.server.registry``). Called from the
    threads the registry starts, one call at a time (a lock); the reader's connection is not
    shared. Any failure closes the connection and is raised as a
    :class:`~culture_chat.db.DatabaseError` whose text holds no address or password; one that
    would fail again (an integrity error) as :class:`GrantRefused`.
    """

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conn: Any = None
        self._lock = threading.Lock()

    def __call__(self, email: str, room: str) -> None:
        from culture_chat.db.connect import connect, describe, is_permanent, limit_waits

        with self._lock:
            try:
                if self._conn is None or self._conn.closed:
                    self._conn = connect(self._dsn, autocommit=True, **KEEPALIVES)
                    limit_waits(self._conn)
                self._conn.execute(GRANT_SQL, (room, email.lower()))
            except DatabaseError:
                self.close()
                raise
            except Exception as exc:  # a lost connection, a timeout, an integrity error
                self.close()
                error = GrantRefused if is_permanent(exc) else DatabaseError
                raise error(describe(exc, self._dsn)) from None

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # nosec B110
                pass
