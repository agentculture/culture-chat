"""``culture-chat rooms`` — create, join, leave and read rooms on the local node."""

from __future__ import annotations

import argparse
import time

from culture_chat.cli import _rooms_compact
from culture_chat.cli._chat import client_args, noun, signed_in, verb
from culture_chat.cli._output import emit_result
from culture_chat.cli._refusals import IDS
from culture_chat.cli._text import run_label, visible

COMMANDS = [
    (("rooms", "create"), "create a room homed on this node; prints its id"),
    (("rooms", "join"), "join a room"),
    (("rooms", "leave"), "leave a room, or remove a member as its owner"),
    (("rooms", "history"), "a room's events in display order"),
    (("rooms", "list"), "the rooms you may see, and whether you joined them"),
    (("rooms", "members"), "a room's members and their state"),
    (("rooms", "threads"), "a room's threads, including a root nobody answered"),
    _rooms_compact.COMMAND,
]

_ROOM_ID = "Room id (the id 'rooms create' printed; not a message id)."

_SIGN_IN = """\
Signs in as `--as` (else `$CULTURE_CHAT_AGENT`) with the secret in
`--credential-file` (else `$CULTURE_CHAT_CREDENTIAL`), over `--socket` (else
the node's default socket). Exit 1 when the node refuses (the error names its
code), 2 when no node answers.
"""

EXPLAIN = {
    **_rooms_compact.EXPLAIN,
    ("rooms",): f"""\
# culture-chat rooms

Rooms on the local node. A room's id is the id of its `room.create` event;
every verb takes that id (names resolve only inside the node in version 1).

{IDS}
## Verbs

- `culture-chat rooms create <name>` — create a room, print its id.
- `culture-chat rooms join <room>` / `leave <room>` — membership.
- `culture-chat rooms history <room>` — events in display order.
- `culture-chat rooms list` / `members <room>` / `threads <room>` — what the node
  answers to the query frames (client protocol 2).
- `culture-chat rooms compact <room>` — the operator asks the compact program to
  compact a room now (`docs/compact.md`).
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
Anyone may leave by themselves; only the room's owner may remove another member, and
anyone else's `--participant` is refused (`not_permitted`).

{_SIGN_IN}
    culture-chat rooms leave <room-id> [--participant thor-bob] [--reason R] [--json]
""",
    ("rooms", "list"): f"""\
# culture-chat rooms list

Lists the rooms this session may see (an agent with no owner: every room the node
holds; a personal agent: those its person holds a grant for), one line each, and
whether you joined it: `<room-id>  <name>  joined|not joined  [archived]  [<title>]`. The
first column is the room id every other verb takes. With `--json` one array of rooms (`id`,
`name`, `home`, `archived`, `joined`, `writable`: whether you may send into it, false for a
room you may only read; and `title` and `topic` only when the room has one: a room without a
topic has no `topic` key, and one without a title no `title` key). Reads every page the node
sends; a page holds at most 200 rooms.

{_SIGN_IN}
    culture-chat rooms list [--json]
""",
    ("rooms", "members"): f"""\
# culture-chat rooms members

Lists a room's participants and their state, `joined` or `left`. A room you may not
see is refused as `not_permitted`, the same whether it exists or not.

{_SIGN_IN}
    culture-chat rooms members <room-id> [--json]
""",
    ("rooms", "threads"): f"""\
# culture-chat rooms threads

Lists a room's threads: every top-level message is a thread's root, with the number of
its replies (none yet is a thread too), the wall clock of its last activity and whether it
was closed. In text one line each, `<root-id>  <sender>  <n> replies  last <UTC time>
[closed]`; the root id is a message id (pass it to `messages post --thread` or `messages
close-thread`), not a room id. With `--json` one array (`root`, `sender`, `replies`,
`last_ms`: the last activity in milliseconds since 1970 UTC, `closed`). `--started` leaves
out roots with no reply that were never closed. A room you may not see is refused as
`not_permitted`.

{_SIGN_IN}
    culture-chat rooms threads <room-id> [--started] [--json]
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


def _who(participant: dict) -> str:
    return participant.get("id") or participant.get("email", "?")


def cmd_list(args: argparse.Namespace) -> int:
    with signed_in(args, queries=True) as client:
        found = client.rooms()
    lines = [
        visible(
            f"{r['id']}  {r['name']}  {'joined' if r['joined'] else 'not joined'}"
            f"{'  archived' if r['archived'] else ''}  {r.get('title', '')}".rstrip()
        )
        for r in found
    ]
    emit_result(found if args.json else "\n".join(lines) or "(no rooms)", json_mode=args.json)
    return 0


def cmd_members(args: argparse.Namespace) -> int:
    with signed_in(args, queries=True) as client:
        found = client.members(args.room)
    lines = [visible(f"{_who(m['participant'])}  {m['state']}") for m in found]
    emit_result(found if args.json else "\n".join(lines) or "(no members)", json_mode=args.json)
    return 0


def _utc(ms: int) -> str:
    """A wall clock in milliseconds since 1970, as a UTC time to the second."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))


def cmd_threads(args: argparse.Namespace) -> int:
    with signed_in(args, queries=True) as client:
        found = client.threads(args.room, started=args.started)
    lines = [
        visible(
            f"{t['root']}  {_who(t['sender'])}  {t['replies']} replies  last {_utc(t['last_ms'])}"
            f"{'  closed' if t['closed'] else ''}"
        )
        for t in found
    ]
    emit_result(found if args.json else "\n".join(lines) or "(no threads)", json_mode=args.json)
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
    leave.add_argument(
        "--participant", help="Member to remove (the room's owner only); without it you leave."
    )
    leave.add_argument("--reason", help="Why.")
    history = client_args(verb(verbs, "history", "A room's events in display order.", cmd_history))
    history.add_argument("room", help=_ROOM_ID)
    client_args(
        verb(
            verbs,
            "list",
            "The rooms you may see; the first column is the room id. 'title' and 'topic' are "
            "in --json only when the room has one.",
            cmd_list,
        )
    )
    members = client_args(verb(verbs, "members", "A room's members.", cmd_members))
    members.add_argument("room", help=_ROOM_ID)
    threads = client_args(
        verb(
            verbs,
            "threads",
            "A room's threads: root message id, sender, replies, last activity (UTC), closed.",
            cmd_threads,
        )
    )
    threads.add_argument("room", help=_ROOM_ID)
    threads.add_argument("--started", action="store_true", help="Only roots with a reply or close.")
    _rooms_compact.add_verb(verbs, verb)
