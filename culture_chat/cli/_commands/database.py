"""``culture-chat database`` — backup and restore of the chat's own Postgres database."""

from __future__ import annotations

import argparse

from culture_chat.cli._chat import noun, verb
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result

COMMANDS = [
    (("database", "backup"), "dump the chat's database to a new file of mode 0600"),
    (("database", "restore"), "restore a dump into an empty database"),
]

_TOOLS = (
    "Tools: pg_dump and pg_restore of PostgreSQL 17 from PATH. Where the host has none, run\n"
    "them in the Postgres container: `--pg-dump 'docker exec -i <container> pg_dump'` and\n"
    "`--tool-dsn <the address as the container sees it>` (a password in it reaches the tool by\n"
    "`-e PGPASSWORD`, passed by name)."
)

EXPLAIN = {
    ("database",): f"""\
# culture-chat database

Backup and restore of the chat's own Postgres database (`CULTURE_CHAT_PG_DSN`), with
`pg_dump` and `pg_restore`. See `docs/database.md`.

## Verbs

- `culture-chat database backup --to FILE` — dump to a new file of mode 0600.
- `culture-chat database restore --from FILE` — restore into an empty database.
- `culture-chat database overview` — list these verbs.

{_TOOLS}
""",
    ("database", "overview"): """\
# culture-chat database overview

Lists the `database` verbs. Read-only.

    culture-chat database overview [--json]
""",
    ("database", "backup"): f"""\
# culture-chat database backup

Writes a custom-format dump of the chat's database only (not the server's other databases or
roles) to FILE, created with mode 0600. Refuses a FILE inside a git checkout and a FILE that
exists. The password goes to the tool in its environment, never on a command line; nothing
printed holds an address or a password. The dump holds people's addresses: keep it outside
every repository, and never in a tracked file.

{_TOOLS}

    culture-chat database backup --to FILE [--pg-dump CMD] [--tool-dsn DSN] [--json]
""",
    ("database", "restore"): f"""\
# culture-chat database restore

Loads a dump from `database backup` into the database `CULTURE_CHAT_PG_DSN` names, in one
transaction, and prints the counts of people, grants and consents read back. Refuses a
database that already has tables: create an empty one first (with the `vector` extension
available to the role).

{_TOOLS}

    culture-chat database restore --from FILE [--pg-restore CMD] [--tool-dsn DSN] [--json]
""",
}


def _dsn() -> str:
    from culture_chat.db import DatabaseError
    from culture_chat.db.connect import dsn_from_env

    try:
        return dsn_from_env()
    except DatabaseError as err:
        raise CliError(EXIT_ENV_ERROR, str(err), "export it, then try again") from None


def _fail(err: Exception, code: int) -> CliError:
    return CliError(code, str(err), "nothing was written")


def cmd_backup(args: argparse.Namespace) -> int:
    from culture_chat.db import backup

    dsn = _dsn()
    try:
        path = backup.dump(dsn, args.to, pg_dump=args.pg_dump, tool_dsn=args.tool_dsn)
    except backup.BackupError as err:
        raise _fail(
            err, EXIT_ENV_ERROR if isinstance(err, backup.ToolMissingError) else EXIT_USER_ERROR
        ) from None
    out = {"dump": str(path), "mode": "0600", "bytes": path.stat().st_size}
    emit_result(out if args.json else f"wrote {path} (mode 0600, {out['bytes']} bytes)",
                json_mode=args.json)  # fmt: skip
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    from culture_chat.db import DatabaseError, backup
    from culture_chat.db.connect import connect

    dsn = _dsn()
    try:
        with connect(dsn) as conn:
            counts = backup.restore(
                conn, dsn, args.source, pg_restore=args.pg_restore, tool_dsn=args.tool_dsn
            )
    except backup.BackupError as err:
        raise _fail(
            err, EXIT_ENV_ERROR if isinstance(err, backup.ToolMissingError) else EXIT_USER_ERROR
        ) from None
    except DatabaseError as err:
        raise _fail(err, EXIT_ENV_ERROR) from None
    emit_result(
        counts if args.json else "restored: " + ", ".join(f"{k} {v}" for k, v in counts.items()),
        json_mode=args.json,
    )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(
        sub, "database", "Backup and restore of the chat's database (see 'database overview').",
        COMMANDS,
    )  # fmt: skip
    backup = verb(verbs, "backup", "Dump the chat's database to a new 0600 file.", cmd_backup)
    backup.add_argument("--to", required=True, help="Path of the new dump file.")
    backup.add_argument("--pg-dump", help="Command to run for pg_dump (default: from PATH).")
    restore = verb(verbs, "restore", "Restore a dump into an empty database.", cmd_restore)
    restore.add_argument("--from", dest="source", required=True, help="The dump file.")
    restore.add_argument("--pg-restore", help="Command for pg_restore (default: from PATH).")
    for p in (backup, restore):
        p.add_argument("--tool-dsn", help="The address as the tool sees it (a container).")
