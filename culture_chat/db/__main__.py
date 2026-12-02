"""``python -m culture_chat.db migrate|check``: create or check the chat's Postgres schema.

``migrate`` applies the shipped migrations under the advisory lock (two programs started at
once create the schema once); ``check`` only verifies the schema is the one this release
knows. Either refuses a newer schema with a message. The database is named by
``CULTURE_CHAT_PG_DSN``. Exit codes follow the CLI contract: 0 ok, 1 usage error, 2 the
database cannot be used (no address, no answer, a schema this release cannot use).
"""

from __future__ import annotations

import sys

from culture_chat.db import DatabaseError

USAGE = "usage: python -m culture_chat.db migrate|check"


def _migrate(conn) -> str:
    from culture_chat.db.migrations import CURRENT_VERSION, migrate

    applied = migrate(conn)
    conn.commit()
    if applied:
        return f"applied {', '.join(applied)}; schema at version {CURRENT_VERSION}"
    return f"schema already at version {CURRENT_VERSION}; nothing applied"


def _check(conn) -> str:
    from culture_chat.db.migrations import require_current

    return f"schema at version {require_current(conn)}, the one this release knows"


VERBS = {"migrate": _migrate, "check": _check}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in VERBS:
        print(USAGE, file=sys.stderr)
        return 1
    try:
        from culture_chat.db.connect import connect, dsn_from_env

        with connect(dsn_from_env()) as conn:
            print(VERBS[argv[0]](conn))
    except DatabaseError as exc:
        print(f"culture-chat db: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
