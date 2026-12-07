"""Connections to the chat's Postgres: the one module of culture-chat that imports psycopg.

A program names its database with ``CULTURE_CHAT_PG_DSN`` (in a service, from an environment
file of mode 0600; never on a command line). ``open_pool`` follows culture-library's use of
psycopg-pool: one pool per process, each connection checked before it is handed out, and a
bounded wait for a free one. Pool sizes are not chosen yet (the spec leaves them open).
"""

from __future__ import annotations

import os
import socket
import threading
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from culture_chat.db import DSN_ENV, DatabaseError, NotReady, Unavailable
from culture_chat.service.redact import redact

CONNECT_TIMEOUT = 10  # seconds, for one connection attempt
POOL_TIMEOUT = 10.0  # seconds to wait for a free pooled connection
#: The node's kept connections (its read of the registry, its write of a creator's grant):
#: the longest one statement may run, and the longest it may wait for a lock, in milliseconds.
#: A read or a write that would hang fails instead, and the next attempt starts afresh.
STATEMENT_TIMEOUT_MS = 10_000
LOCK_TIMEOUT_MS = 5_000
#: The driver's base error, for a module that may not import psycopg itself.
DriverError = psycopg.Error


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
        raise NotReady(f"could not connect to the chat database: {why}") from None


def limit_waits(conn: psycopg.Connection) -> None:
    """Set the session's ``statement_timeout`` and ``lock_timeout`` on ``conn`` to
    :data:`STATEMENT_TIMEOUT_MS` and :data:`LOCK_TIMEOUT_MS` (for the rest of the session; in
    autocommit mode at once, else when the open transaction commits)."""
    conn.execute(
        "SELECT set_config('statement_timeout', %s, false), set_config('lock_timeout', %s, false)",
        (f"{int(STATEMENT_TIMEOUT_MS)}ms", f"{int(LOCK_TIMEOUT_MS)}ms"),
    )


#: What a program's login role holds, read as that role: its attributes, the program role
#: migration 0005 made for it, every role it is a member of (directly or not), and whether it can
#: read any column of the registry.
_ROLE_SQL = (
    "SELECT r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb, r.rolreplication, "
    "(SELECT role_name::text FROM program_roles WHERE program = %s), "
    "ARRAY(SELECT g.rolname::text FROM pg_catalog.pg_roles g WHERE g.oid <> r.oid "
    "AND pg_has_role(r.oid, g.oid, 'MEMBER') ORDER BY 1), "
    "has_any_column_privilege('people', 'SELECT') OR has_any_column_privilege('grants', 'SELECT') "
    "OR has_any_column_privilege('consents', 'SELECT') "
    "FROM pg_catalog.pg_roles r WHERE r.rolname = current_user"
)
_ATTRIBUTES = ("SUPERUSER", "BYPASSRLS", "CREATEROLE", "CREATEDB", "REPLICATION")


def check_program_role(conn: psycopg.Connection, program: str) -> None:
    """Refuse (:class:`DatabaseError`) a connection whose role is more than a login role of
    ``program``'s role (``web`` or ``embed``; migration 0005): a superuser, a role with
    BYPASSRLS, CREATEROLE, CREATEDB or REPLICATION, a member of any role but that one (directly
    or not), or one that can read people, grants or consents. Run at each start, so a right
    added after the migration is caught. The text names the roles, never an address."""
    row = conn.execute(_ROLE_SQL, (program,)).fetchone()
    if row is None or row[5] is None:
        raise DatabaseError(f"the database names no {program} role (migration 0005)")
    who, group, members = conn.info.user, row[5], list(row[6])
    held = [name for name, on in zip(_ATTRIBUTES, row[:5]) if on]
    if held:
        raise DatabaseError(
            f"the role {who} holds {', '.join(held)}: the {program} program connects only as a "
            f"login role of {group} with no other right (docs/database.md)"
        )
    if members != [group]:
        raise DatabaseError(
            f"the role {who} must be a member of {group} and of no other role, and is a member "
            f"of: {', '.join(members) or 'none'} (docs/database.md)"
        )
    if row[7]:
        raise DatabaseError(
            f"the role {who} can read people, grants or consents: the {program} program refuses "
            "to start (docs/database.md)"
        )


def is_permanent(exc: BaseException) -> bool:
    """Whether a failed statement would fail the same way again: an integrity error (a foreign
    key whose row is gone, a check, a unique key). A lost connection or a timeout is not."""
    return isinstance(exc, psycopg.errors.IntegrityError)


def refuses_data(exc: BaseException) -> bool:
    """Whether a failed statement was refused for the data it carried (a value out of range, a
    check, a key): the same data would be refused again. A lost connection or a timeout is not."""
    return isinstance(exc, (psycopg.errors.DataError, psycopg.errors.IntegrityError))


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
    """The server's primary message when it sent one (a statement's error, without its CONTEXT
    lines); else the last line libpq gave, which says why (refused, timed out, auth) without
    the DSN."""
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None) if isinstance(exc, psycopg.Error) else None
    if isinstance(primary, str) and primary.strip():
        return " ".join(primary.split())
    lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
    return lines[-1] if lines else type(exc).__name__


def open_pool(
    dsn: str, *, min_size: int = 1, max_size: int = 4, check: bool = True
) -> ConnectionPool:
    """A pool whose connections are checked before use (unless ``check`` is false: then the
    caller checks, as :class:`QuickPool` does); close it (or use ``with``) when done."""
    return ConnectionPool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        timeout=POOL_TIMEOUT,
        check=ConnectionPool.check_connection if check else None,
        kwargs={"connect_timeout": CONNECT_TIMEOUT},
        open=True,
    )


#: Seconds a request waits for a pooled connection before it goes past the pool.
QUICK_WAIT = 2.0
#: Seconds for a connection opened past the pool to be made (libpq takes no less than 2).
DIRECT_TIMEOUT = 2
#: Seconds the check of a pooled connection may take, and seconds one piece of work may take
#: in all. Past either, the connection's socket is cut and the request is told the database
#: did not answer: a server that keeps the socket open and says nothing holds no request.
CHECK_DEADLINE = 2.0
WORK_DEADLINE = 5.0
#: What a request is told when the database did not answer it: no address, no reason.
NO_ANSWER = "the chat database did not answer"
#: Connections open past the pool at one time. A request that would need one more is refused.
DIRECT_MOST = 2


def _cut(conn: psycopg.Connection) -> None:
    """End a connection's socket from another thread: the thread waiting on it gets an error.
    The socket is shut down through a copy of its descriptor; the connection object, which is
    not safe to use from two threads, is not touched."""
    try:
        copy = socket.socket(fileno=os.dup(conn.fileno()))
    except (OSError, psycopg.Error):
        return  # closed already
    with copy:
        try:
            copy.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


@contextmanager
def _deadline(conn: psycopg.Connection, seconds: float) -> Iterator[None]:
    timer = threading.Timer(seconds, _cut, (conn,))
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


class QuickPool:
    """A pool for a program that answers people: a database that does not answer costs a
    request seconds, never the pool's whole wait or a wait with no end, and the first request
    after it is back is answered.

    - A pooled connection is checked here, under :data:`CHECK_DEADLINE` (the pool is opened
      with no check of its own, which has no deadline), and the work done on it is held to
      :data:`WORK_DEADLINE`: a database that keeps its sockets open and says nothing is cut.
    - A pool whose connections all broke makes new ones with a growing pause between
      attempts, so for a while after the database is back it has none (seen on a real node:
      20 to 55 seconds). So a request the pool cannot serve (no free connection within
      :data:`QUICK_WAIT`, or one that fails its check) opens a connection of its own, at most
      :data:`DIRECT_MOST` at a time: a pool that is only busy does not turn into more
      connections than that.
    - While the database is away (``away``: the last connection past the pool failed) the pool
      is not asked at all, and each request tries one connection of its own; the first that
      is made ends that state.

    A request the database does not answer raises :class:`~culture_chat.db.Unavailable`, whose
    text holds no address. A statement the database refused while the connection lives (a
    timeout it set, a deadlock, a full disk) is not that: it is raised as it is.
    """

    def __init__(self, dsn: str, pool: ConnectionPool, wait: float = QUICK_WAIT):
        self._dsn, self._pool, self._wait = dsn, pool, wait
        self.away = False
        self._direct = threading.BoundedSemaphore(DIRECT_MOST)

    def close(self) -> None:
        self._pool.close()

    def _pooled(self, stack: ExitStack) -> psycopg.Connection | None:
        """A checked connection of the pool, or ``None`` when it has none that answers."""
        held = ExitStack()
        try:
            conn = held.enter_context(self._pool.connection(timeout=self._wait))
        except PoolTimeout:
            return None
        try:
            with _deadline(conn, CHECK_DEADLINE):
                conn.execute("SELECT 1")
        except psycopg.OperationalError as err:
            held.__exit__(type(err), err, err.__traceback__)  # given back broken: discarded
            return None
        stack.push(held)
        return conn

    def _own(self, stack: ExitStack) -> psycopg.Connection:
        """A connection past the pool, for this request only."""
        if not self._direct.acquire(blocking=False):
            raise Unavailable(NO_ANSWER)
        stack.callback(self._direct.release)
        try:
            conn = psycopg.connect(self._dsn, connect_timeout=DIRECT_TIMEOUT)
        except psycopg.OperationalError:
            self.away = True
            raise Unavailable(NO_ANSWER) from None
        self.away = False
        return stack.enter_context(conn)

    def _acquire(self, stack: ExitStack) -> psycopg.Connection:
        conn = None if self.away else self._pooled(stack)
        if conn is None:
            conn = self._own(stack)
        stack.enter_context(_deadline(conn, WORK_DEADLINE))
        return conn

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        """A connection for one piece of work, committed and given back at the end."""
        lost = True  # an error with no connection held, or at the commit, is the database's
        try:
            with ExitStack() as stack:
                conn = self._acquire(stack)
                try:
                    yield conn
                except psycopg.OperationalError:
                    lost = bool(conn.closed or conn.broken)
                    raise
        except psycopg.OperationalError:
            if lost:
                raise Unavailable(NO_ANSWER) from None
            raise
