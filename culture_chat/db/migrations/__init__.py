"""Numbered SQL migrations, applied once each, under an advisory lock.

Every schema change ships as ``culture_chat/db/migrations/NNNN_name.sql`` (four digits,
numbered from 0000 with no gaps). :func:`migrate` applies the files a database has not seen
yet, in order, inside the caller's transaction, and records each in ``schema_version`` (made
by 0000). Postgres DDL is transactional, so a failing file rolls back every file of the call.

Programs started at once against one database (the node, and later the web, embed and
compact programs) are serialised by a transaction-level advisory lock: the loser re-reads
``schema_version`` after the winner commits and applies nothing. A database whose schema is
newer than the files shipped here is refused with a :class:`SchemaError` that says so, never
used until a missing column fails. :func:`require_current` is the check for a program that
does not migrate. The design follows culture-library's runner (cited, not imported).

This module never imports psycopg: it only calls ``conn.execute``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Iterable

from culture_chat.db import SchemaBehind, SchemaError

#: The ``pg_advisory_xact_lock`` key of the runner: "chatmigr" in ASCII, a fixed bigint that
#: does not collide with another product's key on a shared server.
LOCK_KEY = 0x636861746D696772

_FILE_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str  # the file name without ".sql", e.g. "0000_schema_version"
    sql: str


def load(directory: str | Path | None = None) -> list[Migration]:
    """The migrations in ``directory`` (default: the files shipped in this package), in order."""
    root: Any = Path(directory) if directory is not None else resources.files(__name__)
    found: dict[int, Migration] = {}
    for entry in sorted(root.iterdir(), key=lambda e: e.name):
        if not entry.name.endswith(".sql"):
            continue
        match = _FILE_RE.match(entry.name)
        if match is None:
            raise SchemaError(
                f"migration file {entry.name!r} is not named NNNN_name.sql "
                "(four digits, then lowercase letters, digits and underscores)"
            )
        version = int(match.group(1))
        if version in found:
            raise SchemaError(
                f"duplicate migration version {version:04d}: {found[version].name} and "
                f"{entry.name[:-4]}"
            )
        found[version] = Migration(version, entry.name[:-4], entry.read_text(encoding="utf-8"))
    versions = sorted(found)
    if not versions or versions[0] != 0:
        raise SchemaError("migrations must start at 0000 (the schema_version ledger)")
    for expected, version in enumerate(versions):
        if version != expected:
            raise SchemaError(
                f"migration numbering has a gap: {expected:04d} is missing before "
                f"{found[version].name}"
            )
    return [found[v] for v in versions]


_SHIPPED = load()
CURRENT_VERSION = _SHIPPED[-1].version

# A plain MVCC read of pg_class, not to_regclass(): to_regclass caches a negative entry when
# the table is missing, and taking the advisory lock does not clear it, so a program that lost
# the race would still see no ledger after the winner committed and run 0000 again.
_EXISTS_SQL = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_class"
    " WHERE relname = 'schema_version' AND relnamespace = current_schema()::regnamespace)"
)


def _applied(conn: Any) -> dict[int, str]:
    if not conn.execute(_EXISTS_SQL).fetchone()[0]:
        return {}
    rows = conn.execute("SELECT version, name FROM schema_version").fetchall()
    return {row[0]: row[1] for row in rows}


def _refuse_newer(applied: dict[int, str], current: int) -> None:
    ahead = sorted(v for v in applied if v > current)
    if ahead:
        raise SchemaError(
            f"the chat database's schema is at version {ahead[-1]}, newer than this "
            f"culture-chat knows (it ships migrations up to {current}): a newer culture-chat "
            "migrated it. Run that release or a later one, or restore a backup taken before "
            "the upgrade."
        )


def _pending(applied: dict[int, str], shipped: list[Migration]) -> list[Migration]:
    """The migrations still to apply; raises if the database's history disagrees with ours."""
    _refuse_newer(applied, shipped[-1].version)
    known = {m.version: m.name for m in shipped}
    for version, name in sorted(applied.items()):
        if known[version] != name:
            raise SchemaError(
                f"the chat database records migration {version} as {name!r}, but this "
                f"culture-chat ships {known[version]!r}: the database and the code have "
                "diverged. Run the release that migrated it, or restore a matching backup."
            )
    pending = [m for m in shipped if m.version not in applied]
    if pending and applied and pending[0].version < max(applied):
        raise SchemaError(
            f"the chat database is missing migration {pending[0].name} below applied version "
            f"{max(applied)}: its history has a hole. Restore a backup that matches a release."
        )
    return pending


def schema_version(conn: Any) -> int | None:
    """The highest migration the database records, or None when it has no ledger."""
    applied = _applied(conn)
    return max(applied) if applied else None


def migrate(conn: Any, shipped: Iterable[Migration] | None = None) -> list[str]:
    """Apply the pending migrations inside ``conn``'s open transaction; return their names.

    ``conn`` must not be in autocommit mode: the advisory lock and the DDL share the
    caller's transaction so that they commit (or roll back) together. The caller commits.
    """
    if getattr(conn, "autocommit", False):
        raise SchemaError(
            "migrate() needs a connection inside a transaction (autocommit off), so the "
            "migrations and their schema_version rows commit or roll back together"
        )
    shipped = list(shipped) if shipped is not None else _SHIPPED
    if not _pending(_applied(conn), shipped):
        return []
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    pending = _pending(_applied(conn), shipped)  # re-read: a racing program may have won
    for migration in pending:
        conn.execute(migration.sql)
        conn.execute(
            "INSERT INTO schema_version (version, name, applied_at) VALUES (%s, %s, now())",
            (migration.version, migration.name),
        )
    return [m.name for m in pending]


def require_current(conn: Any) -> int:
    """For a program that does not migrate: the schema must be exactly the one shipped here.

    A newer schema is refused (this program would misread it), and so is an older or missing
    one (the program that migrates, the node, has not run this release yet).
    """
    applied = _applied(conn)
    if not applied:
        raise SchemaBehind(
            "the chat database's schema has not been created: start the program that "
            "migrates it (python -m culture_chat.db migrate) first"
        )
    _refuse_newer(applied, CURRENT_VERSION)
    _pending(applied, _SHIPPED)  # a diverged history is refused here too
    if max(applied) < CURRENT_VERSION:
        raise SchemaBehind(
            f"the chat database's schema is at version {max(applied)}, older than this "
            f"culture-chat needs ({CURRENT_VERSION}): migrate it first"
        )
    return CURRENT_VERSION
