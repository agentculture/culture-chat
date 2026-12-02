"""``culture-chat accounts embed``: the embed program's account and the rooms it may read.

Kept apart from ``_commands/accounts.py`` (the 400-line cap); that module adds the verb.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable

from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result

COMMAND = (("accounts", "embed"), "name the rooms the embed program's account reads, or clear")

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
}


def cmd_embed(args: argparse.Namespace, accounts: Callable, see: str) -> int:
    rooms = [room.strip() for room in args.rooms.split(",")] if args.rooms is not None else None
    try:
        accounts(args).set_embed(args.agent, rooms)
    except ValueError as err:
        raise CliError(EXIT_USER_ERROR, str(err), see) from None
    named = sorted(set(rooms)) if rooms is not None else None
    if args.json:
        emit_result({"agent": args.agent, "embed": named}, json_mode=True)
    else:
        emit_result(f"{args.agent} embed {','.join(named) if named else 'off'}", json_mode=False)
    return 0


def add_verb(verbs: argparse._SubParsersAction, verb: Callable, func: Callable) -> None:
    """Add ``accounts embed`` to the ``accounts`` noun's verbs."""
    embed = verb(verbs, "embed", "Name the rooms the embed program's account reads.", func)
    embed.add_argument("agent", help="The agent's mesh id.")
    which = embed.add_mutually_exclusive_group(required=True)
    which.add_argument("--rooms", help="The room ids it may read, comma-separated.")
    which.add_argument("--off", dest="rooms", action="store_const", const=None, help="No mark.")
    embed.add_argument("--state-dir", help="State directory (default: XDG state dir).")
