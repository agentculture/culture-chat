"""``culture-chat rooms`` — create, join, leave and read rooms on the local node."""

from __future__ import annotations

import argparse

from culture_chat.cli._chat import client_args, noun, signed_in, verb
from culture_chat.cli._output import emit_result
from culture_chat.cli._text import run_label, visible

COMMANDS = [
    (("rooms", "create"), "create a room homed on this node; prints its id"),
    (("rooms", "join"), "join a room"),
    (("rooms", "leave"), "leave a room, or remove a member as its owner"),
    (("rooms", "history"), "a room's events in display order"),
]

_ROOM_ID = "Room id."

_SIGN_IN = """\
Signs in as `--as` (else `$CULTURE_CHAT_AGENT`) with the secret in
`--credential-file` (else `$CULTURE_CHAT_CREDENTIAL`), over `--socket` (else
the node's default socket). Exit 1 when the node refuses (the error names its
code), 2 when no node answers.
"""

EXPLAIN = {
    ("rooms",): """\
# culture-chat rooms

Rooms on the local node. A room's id is the id of its `room.create` event;
every verb takes that id (names resolve only inside the node in version 1).

## Verbs

- `culture-chat rooms create <name>` — create a room, print its id.
- `culture-chat rooms join <room>` / `leave <room>` — membership.
- `culture-chat rooms history <room>` — events in display order.
- `culture-chat rooms overview` — list these verbs.
""",
    ("rooms", "overview"): """\
# culture-chat rooms overview

Lists the `rooms` verbs. Read-only.

    culture-chat rooms overview [--json]
""",
    ("rooms", "create"): f"""\
# culture-chat rooms create

Creates a room homed on this node with you as its owner and prints its id
(with `--json`: `room`). Default scope: this node only; `--node` adds nodes
to a listed scope, `--mesh` makes it every trusted node. A name the node
already holds is refused (`invalid`). Creating does not join.

{_SIGN_IN}
    culture-chat rooms create general [--title T] [--topic T] [--node atlas] [--json]
""",
    ("rooms", "join"): f"""\
# culture-chat rooms join

Joins a room by id and prints the `member.join` event id.

{_SIGN_IN}
    culture-chat rooms join <room-id> [--json]
""",
    ("rooms", "leave"): f"""\
# culture-chat rooms leave

Leaves a room, or, as its owner, removes `--participant`. Prints the event id.

{_SIGN_IN}
    culture-chat rooms leave <room-id> [--participant thor-bob] [--reason R] [--json]
""",
    ("rooms", "history"): f"""\
# culture-chat rooms history

Prints a room's events in display order: text lines `<sender>: <text>`, or
with `--json` one array of events. You must be a member. Run output from the
run bridge is marked after the sender: `[run <id> question]`, `[run <id>
result]` and `[run <id> notice]` (a `run.notice`); it is untrusted text, never
a mention.

{_SIGN_IN}
    culture-chat rooms history <room-id> [--json]
""",
}


def _sender(event: dict) -> str:
    sender = event["sender"]
    return sender.get("id") or sender.get("email") or sender.get("node", "?")


def _line(event: dict) -> str:
    """One history line for a person to read; control characters are shown as escapes."""
    data, who = event["data"], _sender(event)
    if event["type"] in ("message.post", "run.notice"):  # a notice is shown as run output
        thread = f" [thread {data['thread']}]" if "thread" in data else ""
        return visible(f"{who}{run_label(event)}: {data['text']}{thread}")
    return visible(f"* {who} {event['type']} {event['id']}")


def cmd_create(args: argparse.Namespace) -> int:
    with signed_in(args) as client:
        scope = {"mode": "mesh"} if args.mesh else None
        if args.node and not args.mesh:
            scope = {"mode": "listed", "nodes": [client.node, *args.node]}
        room = client.create_room(args.name, scope=scope, title=args.title, topic=args.topic)
    emit_result({"room": room} if args.json else room, json_mode=args.json)
    return 0


def cmd_join(args: argparse.Namespace) -> int:
    with signed_in(args) as client:
        event_id = client.join(args.room)
    emit_result({"id": event_id} if args.json else event_id, json_mode=args.json)
    return 0


def cmd_leave(args: argparse.Namespace) -> int:
    with signed_in(args) as client:
        event_id = client.leave(args.room, participant=args.participant, reason=args.reason)
    emit_result({"id": event_id} if args.json else event_id, json_mode=args.json)
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    with signed_in(args) as client:
        events = client.history(args.room)
    if args.json:
        emit_result(events, json_mode=True)
    else:
        emit_result("\n".join(_line(e) for e in events) or "(no events)", json_mode=False)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(sub, "rooms", "Rooms on the local node (see 'rooms overview').", COMMANDS)
    create = client_args(verb(verbs, "create", "Create a room; prints its id.", cmd_create))
    create.add_argument("name", help="Room name: [a-z0-9][a-z0-9._-]{0,63}.")
    create.add_argument("--title", help="Room title.")
    create.add_argument("--topic", help="Room topic.")
    create.add_argument("--node", action="append", help="Another node in the listed scope.")
    create.add_argument("--mesh", action="store_true", help="Scope: every trusted node.")
    join = client_args(verb(verbs, "join", "Join a room.", cmd_join))
    join.add_argument("room", help=_ROOM_ID)
    leave = client_args(verb(verbs, "leave", "Leave a room or remove a member.", cmd_leave))
    leave.add_argument("room", help=_ROOM_ID)
    leave.add_argument("--participant", help="Member to remove (owner only).")
    leave.add_argument("--reason", help="Why.")
    history = client_args(verb(verbs, "history", "A room's events in display order.", cmd_history))
    history.add_argument("room", help=_ROOM_ID)
