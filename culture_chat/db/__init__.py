"""The chat's Postgres: the registry of people, grants and web sessions, and the vectors.

Design record Decision 13 (culture-agents ``docs/d3/part-two-design.md``, approved by the
owner on 2026-12-02) puts these in Postgres with pgvector; the node's signed message log stays
in its own store (``culture_chat/store/``). The schema is created and changed only by the
numbered SQL files in ``migrations/``, applied under an advisory lock (``migrations``), and a
program refuses a schema newer than it knows (``docs/database.md``).

Only this package imports ``psycopg``, and only in ``connect``: this module and
``migrations`` use the connection they are given. The client, the CLI and the accounts module
never import it (``tests/test_boundaries.py``). Nothing here is wired to the node yet.
"""

from __future__ import annotations

#: The environment variable that names the database a program connects to.
DSN_ENV = "CULTURE_CHAT_PG_DSN"


class DatabaseError(Exception):
    """The database cannot be used: no address, no answer, or a schema this code cannot use."""


class Unavailable(DatabaseError):
    """The database did not answer a running program just now. Nothing is wrong with the
    request: the same request may be answered in a moment."""


class NotReady(DatabaseError):
    """The database may be usable in a moment: it does not answer, or the node has not
    migrated it to this release yet (the node grants the programs' roles their rights in a
    migration). A program that starts beside the node waits a bounded time on this."""


class SchemaError(DatabaseError):
    """The migrations on disk and the database's ``schema_version`` cannot be reconciled."""


class SchemaBehind(SchemaError, NotReady):
    """The schema is missing or older than this release: the node has not migrated it yet."""
