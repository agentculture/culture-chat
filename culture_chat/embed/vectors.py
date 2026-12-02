"""The embed program's writes to Postgres: one vector per message id, in the ``vectors`` table.

It connects as the embed role (migration 0005: it may insert vectors and read their message ids,
nothing else), refuses a schema it does not know (``require_current``; it never migrates), and
uses one connection with the same bounded waits as the node's (``connect.limit_waits``). A write
that would repeat a message id changes nothing (``ON CONFLICT DO NOTHING``). Every failure is a
``DatabaseError`` whose text holds no address or password; a lost connection is opened again on
the next call. A write the database refuses for its data (a value out of range, a check, a key)
is a :class:`VectorRefused`: that one message's failure, not the database's.

Each connection is checked once opened (``connect.check_program_role``): the role it connects as
must be a login role of this database's embed role and nothing more, else it is refused.
"""

from __future__ import annotations

from typing import Any

from culture_chat.db import DatabaseError

#: The program role the embed program's login must belong to (``connect.check_program_role``).
PROGRAM = "embed"


class VectorRefused(DatabaseError):
    """The database refused one vector for its data; the database itself answers."""


_KNOWN = "SELECT message_id FROM vectors WHERE message_id = ANY(%s)"
_WRITE = (
    "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s::vector, %s) "
    "ON CONFLICT (message_id) DO NOTHING"
)


def as_literal(vector: list[float]) -> str:
    """pgvector's text form of a vector (``[0.1,0.2,...]``); no adapter is needed."""
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


class Vectors:
    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conn: Any = None

    def _connection(self) -> Any:
        from culture_chat.db.connect import check_program_role, connect, limit_waits
        from culture_chat.db.migrations import require_current

        if self._conn is None or self._conn.closed:
            conn = connect(self._dsn, autocommit=True)
            try:
                require_current(conn)
                check_program_role(conn, PROGRAM)
                limit_waits(conn)
            except BaseException:
                conn.close()
                raise
            self._conn = conn
        return self._conn

    def _run(self, sql: str, params: tuple) -> list[tuple]:
        from culture_chat.db.connect import DriverError, describe, refuses_data

        try:
            cur = self._connection().execute(sql, params)
            return cur.fetchall() if cur.description else []
        except DatabaseError:
            self.close()
            raise
        except DriverError as err:  # psycopg's own errors, named without importing psycopg here
            if refuses_data(err):  # the connection is still good (autocommit)
                raise VectorRefused(describe(err, self._dsn)) from None
            self.close()
            raise DatabaseError(describe(err, self._dsn)) from None

    def known(self, ids: list[str]) -> set[str]:
        """The ids among ``ids`` that already have a vector."""
        return {row[0] for row in self._run(_KNOWN, (ids,))} if ids else set()

    def write(self, message_id: str, room: str, vector: list[float], model: str) -> None:
        self._run(_WRITE, (message_id, room, as_literal(vector), model))

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
