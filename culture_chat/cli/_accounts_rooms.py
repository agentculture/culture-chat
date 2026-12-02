"""``culture-chat accounts embed|compactor``: the two marks that name the rooms a program reads.

Kept apart from ``_commands/accounts.py`` (the 400-line cap); that module adds the verbs.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable

from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result

COMMANDS = [
    (("accounts", "embed"), "name the rooms the embed program's account reads, or clear"),
    (("accounts", "compactor"), "name the rooms the compact program's account compacts, or clear"),
]

EXPLAIN = {
    ("accounts", "embed"): """\
# culture-chat accounts embed

Marks an account added with `accounts add` as this node's embed program and names
the rooms it may read (`--rooms <room-id>[,<room-id>...]`), or clears the mark
(`--off`). Such an account sends nothing at all (no message, no join, no presence,
no query but `rooms`): every other frame is refused `not_permitted`. It is sent
the events of the named rooms without joining them, and nothing of any other room,
a mention of it included (`docs/protocol/client-v2.md`, "The embed account"). The
mark is local to this node, read at each frame, so clearing it or dropping a room
stops delivery on an open session. An imported account cannot be marked (exit 1).
Exit 1 for an unknown account or a room that is not a room id.

    culture-chat accounts embed thor-embed --rooms thor.<epoch>.2[,...] [--state-dir DIR] [--json]
""",
    ("accounts", "compactor"): """\
# culture-chat accounts compactor

Marks an account added with `accounts add` as this node's compact program and names
the rooms it may read, join and compact (`--rooms <room-id>[,<room-id>...]`), or
clears the mark (`--off`). Only such an account may send a `room.compaction`, in a
named room homed on this node that it is a member of, and it sends nothing else but
the `member.join` and `member.leave` that make it a member (`docs/protocol/v1.md`).
It is sent nothing of a room the mark does not name, a mention of it included, and
may not join one (`not_permitted`). The mark is local to this node and read at each
frame, so dropping a room stops delivery of it on an open session. An account
marked by an earlier build (`"compactor": true`) keeps the mark and names no room
until this verb names them. The program is `culture-chat compact` (`docs/compact.md`).
An imported account cannot be marked (exit 1). Exit 1 for an unknown account or a
room that is not a room id.

    culture-chat accounts compactor thor-compact --rooms thor.<epoch>.2[,...] \\
        [--state-dir DIR] [--json]
""",
}

_HELP = {
    "embed": "Name the rooms the embed program's account reads.",
    "compactor": "Name the rooms the compact program's account compacts.",
}


def cmd_rooms(args: argparse.Namespace, mark: str, accounts: Callable, see: str) -> int:
    """Set or clear one of the two marks; ``accounts(args)`` is the accounts file."""
    rooms = [room.strip() for room in args.rooms.split(",")] if args.rooms is not None else None
    setter = {"embed": "set_embed", "compactor": "set_compactor"}[mark]
    try:
        getattr(accounts(args), setter)(args.agent, rooms)
    except ValueError as err:
        raise CliError(EXIT_USER_ERROR, str(err), see) from None
    named = sorted(set(rooms)) if rooms is not None else None
    if args.json:
        emit_result({"agent": args.agent, mark: named}, json_mode=True)
    else:
        emit_result(f"{args.agent} {mark} {','.join(named) if named else 'off'}", json_mode=False)
    return 0


def add_verbs(verbs: argparse._SubParsersAction, verb: Callable, funcs: dict[str, Callable]):
    """Add ``accounts embed`` and ``accounts compactor`` to the ``accounts`` noun's verbs."""
    for mark in ("embed", "compactor"):
        parser = verb(verbs, mark, _HELP[mark], funcs[mark])
        parser.add_argument("agent", help="The agent's mesh id.")
        which = parser.add_mutually_exclusive_group(required=True)
        which.add_argument("--rooms", help="The room ids, comma-separated.")
        which.add_argument("--off", dest="rooms", action="store_const", const=None, help="No mark.")
        parser.add_argument("--state-dir", help="State directory (default: XDG state dir).")
