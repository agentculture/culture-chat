"""``culture-chat rooms compact``: the operator asks the compact program to compact a room now.

Kept apart from ``_commands/rooms.py``; that module adds the verb. It signs in to nothing: it
writes an ask in the state directory (``culture_chat/compact/asks.py``), which only the OS user
that owns the node's state may write, and the compact program takes it up at its next pass.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result
from culture_chat.paths import state_dir

_SEE = "see: culture-chat explain rooms compact"
COMMAND = (("rooms", "compact"), "ask the compact program to compact a room now (the operator)")

EXPLAIN = {
    ("rooms", "compact"): """\
# culture-chat rooms compact

The operator's ask for a compaction of a room now, whatever its load
(design record Decision 11; `docs/compact.md`). It writes one file,
`<state>/compact-asks/<room>.ask` (directory 0700, file 0600): only the OS user
that owns the node's state can ask this way. The compact program
(`culture-chat compact`) takes it up at its next pass: it compresses the room's
oldest messages after its last compaction, leaving the newest `keep` out, once
the gateway admits a request, and removes the ask. An ask for a room its account's
`compactor` mark does not name, a room homed on another node, or a room with
nothing to compact is dropped with a log line of the program. Asking again while
one waits changes nothing (`asked: false`). At most 256 asks wait; past that it
exits 1. No message is removed or changed by a compaction.

    culture-chat rooms compact <room-id> [--state-dir DIR] [--json]
""",
}


def cmd_compact(args: argparse.Namespace) -> int:
    from culture_chat.compact import asks

    state = Path(args.state_dir) if args.state_dir else state_dir()
    try:
        made = asks.ask(asks.directory(state), args.room, "operator")
    except (asks.AskError, OSError) as err:
        raise CliError(EXIT_USER_ERROR, str(err), _SEE) from None
    if args.json:
        emit_result({"room": args.room, "asked": made}, json_mode=True)
    else:
        said = "asked" if made else "already asked"
        emit_result(f"{args.room} {said}: the compact program takes it up", json_mode=False)
    return 0


def add_verb(verbs: argparse._SubParsersAction, verb) -> None:
    """Add ``rooms compact`` to the ``rooms`` noun's verbs."""
    p = verb(verbs, "compact", "Ask the compact program to compact a room now.", cmd_compact)
    p.add_argument("room", help="Room id.")
    p.add_argument("--state-dir", help="State directory (default: XDG state dir).")
