"""``culture-chat people`` — carry people, grants and consents over from an irc-lens copy."""

from __future__ import annotations

import argparse
from typing import Any

from culture_chat.cli._chat import client_args, noun, signed_in, verb
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result

COMMANDS = [
    (("people", "counts"), "print the counts of an irc-lens copy and of the registry (read-only)"),
    (("people", "import"), "import people, grants and consents from an irc-lens copy"),
]

_SEE = "see: culture-chat explain people import"

EXPLAIN = {
    ("people",): """\
# culture-chat people

The chat's registry of people, grants and consents is in Postgres
(`docs/database.md`). `people import` fills it from a copy of the irc-lens data;
`people counts` prints the numbers to record before and after. The database is named
by `CULTURE_CHAT_PG_DSN`. See `docs/people-import.md`.

## Verbs

- `culture-chat people counts --from FILE` — counts of the copy and of the registry.
- `culture-chat people import --from FILE` — import (`--dry-run` for counts only).
- `culture-chat people overview` — list these verbs.
""",
    ("people", "overview"): """\
# culture-chat people overview

Lists the `people` verbs. Read-only.

    culture-chat people overview [--json]
""",
    ("people", "counts"): """\
# culture-chat people counts

Prints the counts of the irc-lens copy (people per state, grants, consents) and of the
registry (people per state, grants, consents). Run it before the import, and again after:
the people per state must match, and the grants carried plus the grants reported as not
carried must equal the copy's. Read-only; prints no address and no password hash.

    culture-chat people counts --from FILE [--json]
""",
    ("people", "import"): """\
# culture-chat people import

Reads a copy of irc-lens' sqlite file and writes people (with their state), grants per
email and room, and consents to the chat's registry, in one transaction. A person who may
not sign in at irc-lens (removed, banned, an unknown state) is carried in a state the node
refuses; every state but `approved` is refused. A password hash is never read: the
connection to the copy denies it. Running it again changes nothing that did not change in
the copy. `--dry-run` runs the whole write and rolls it back: it prints the counts a real
run would. The report holds counts, and no address unless `--list` is given.

A grant's room is a room **id**, so the import asks the running node for its rooms (the
`rooms` query, an agent session at client protocol 2; use an account with no owner, which
sees every room): pass `--as`, `--credential-file` and `--socket` as for any chat verb. A
channel `#Name` maps to the room named `name` and is written as that room's id. A name that
matches no room, or more than one, is not carried: it is counted, and its room name is listed
(`rooms.no_room`, `rooms.ambiguous`) so you can create the room and run the import again;
the import is idempotent, so the later run carries what the first could not. `--room-map
FILE` (a JSON object of channel to room id) overrides the rule for the channels it names,
and its value is written as it is; when it names every channel, no node is asked. A grant
keeps its level: irc-lens `read` is carried as `read` (the person sees the room and sends
nothing into it), `write` and `ask` as `write`; a changed level is applied on the next run, and
the report counts the grants carried per level. Grants of other kinds, and channels that map
to nothing or to the same name, are not carried and are counted in the report. The import on
real data is NOT VERIFIED until the owner provides a copy.

    culture-chat people import --from FILE [--as ID --credential-file F --socket S]
        [--room-map FILE] [--dry-run] [--list] [--json]
""",
}


def _source(args: argparse.Namespace) -> Any:
    from culture_chat.db import irclens_source as isrc

    try:
        return isrc, isrc.read_source(isrc.open_source(args.source))
    except isrc.SourceError as err:
        raise CliError(EXIT_USER_ERROR, str(err), "nothing was read or written") from None


def _node_rooms(args: argparse.Namespace, src: Any, overrides: dict[str, str]) -> dict:
    """Room name to the ids of the rooms of that name, from the running node's ``rooms`` query.

    Asked only when a channel is left to the rule (not every channel is in the mapping file);
    then the node must answer, and a node that does not is an error before anything is written.
    """
    channels = {r for _e, kind, r, _l in src.grants if kind == "channel"}
    if not channels - set(overrides):
        return {}
    by_name: dict[str, list[str]] = {}
    with signed_in(args, queries=True) as node:
        for room in node.rooms():
            by_name.setdefault(room["name"], []).append(room["id"])
    return by_name


def _connect() -> Any:
    from culture_chat.db import DatabaseError
    from culture_chat.db.connect import connect, dsn_from_env
    from culture_chat.db.migrations import require_current

    try:
        conn = connect(dsn_from_env())
        require_current(conn)
        conn.commit()
        return conn
    except DatabaseError as err:
        raise CliError(
            EXIT_ENV_ERROR, str(err), "python -m culture_chat.db migrate, then try again"
        ) from None


def _fmt(counts: dict[str, Any]) -> str:
    people = ", ".join(f"{k} {v}" for k, v in counts["people"].items())
    return f"people {counts['people_total']} ({people}); grants {counts['grants']}; " + (
        f"consents {counts['consents']}"
    )


def cmd_counts(args: argparse.Namespace) -> int:
    from culture_chat.db import people_import as imp

    _isrc, src = _source(args)
    conn = _connect()
    with conn:
        result = {"source": imp.source_counts(src), "registry": imp.registry_counts(conn)}
    if args.json:
        emit_result(result, json_mode=True)
    else:
        emit_result(
            f"source: {_fmt(result['source'])}\nregistry: {_fmt(result['registry'])}",
            json_mode=False,
        )
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    from culture_chat.db import people_import as imp

    isrc, src = _source(args)
    try:
        overrides = isrc.load_room_map(args.room_map)
    except isrc.SourceError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _SEE) from None
    node_rooms = _node_rooms(args, src, overrides)
    conn = _connect()
    with conn:
        try:
            report = imp.run_import(conn, src, overrides, node_rooms, list_people=args.list)
        except Exception:
            conn.rollback()
            raise
        (conn.rollback if args.dry_run else conn.commit)()
    report = {"dry_run": args.dry_run, **report}
    if args.json:
        emit_result(report, json_mode=True)
        return 0
    p, g, c = report["people"], report["grants"], report["consents"]
    lines = [
        ("dry run (nothing written): " if args.dry_run else "")
        + f"people added {p['added']}, updated {p['updated']}, unchanged {p['unchanged']}",
        f"grants added {g['added']}, updated {g['updated']}, unchanged {g['unchanged']}, "
        f"carried by level {g['carried_by_level']}, not carried {g['not_carried']} "
        f"{g['not_carried_by_reason']}, in the registry but not in the copy "
        f"{g['absent_from_source']}",
        f"consents added {c['added']}, unchanged {c['unchanged']}, not carried {c['not_carried']}",
        f"rooms mapped {len(report['rooms']['mapped'])}, unmappable "
        f"{report['rooms']['unmappable']}, conflicts {report['rooms']['conflicts']}, "
        f"no room of that name {report['rooms']['no_room']}, "
        f"more than one {report['rooms']['ambiguous']}",
    ]
    lines += [f"{x['state']} {x['email']}" for x in report.get("people_list", [])]
    emit_result("\n".join(lines), json_mode=False)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(
        sub, "people", "Import people from an irc-lens copy (see 'people overview').", COMMANDS
    )
    counts = verb(verbs, "counts", "Print the counts of the copy and of the registry.", cmd_counts)
    imp = verb(verbs, "import", "Import people, grants and consents.", cmd_import)
    for p in (counts, imp):
        p.add_argument("--from", dest="source", required=True, help="The irc-lens sqlite copy.")
    client_args(imp)  # the node that tells the rooms' ids (an agent account with no owner)
    imp.add_argument("--room-map", help="JSON object of IRC channel to chat room id.")
    imp.add_argument("--dry-run", action="store_true", help="Run, print counts, write nothing.")
    imp.add_argument("--list", action="store_true", help="Also print each address and state.")
