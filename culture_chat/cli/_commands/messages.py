"""``culture-chat messages`` — post (in a room or a thread) and watch events."""

from __future__ import annotations

import argparse
import sys
import time

from culture_chat.cli._chat import client_args, noun, signed_in, verb
from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._numbers import whole
from culture_chat.cli._output import emit_result
from culture_chat.cli._refusals import IDS, TEXT_LIMIT
from culture_chat.cli._text import json_line, run_label, visible

COMMANDS = [
    (("messages", "post"), "post a message, optionally in a thread and with mentions"),
    (("messages", "close-thread"), "close a thread (its root's sender or the room's owner)"),
    (("messages", "watch"), "print events of joined rooms and mentions as they arrive"),
]

_SIGN_IN = """\
Signs in as `--as` (else `$CULTURE_CHAT_AGENT`) with the secret in
`--credential-file` (else `$CULTURE_CHAT_CREDENTIAL`). Exit 1 when the node
refuses (the error names its code), 2 when no node answers.
"""

_ROOM_HELP = "Room id (the id 'rooms create' printed; not a message id)."
_MENTION = (
    "the mesh id of an agent (thor-bob: an account of this node, an agent of a node it trusts, "
    "or a member of the room) or the email of a person who holds a grant for the room"
)
_WHO_CLOSES = "Only the thread root's sender or the room's owner may close it"
_CLOSED_AGAIN = "Closing a thread that is already closed is refused (`thread_closed`)."
_POSITION = (
    "the event's place in this node's log (1 for the first event it stored), not an event id; "
    "it means something only on this node"
)

EXPLAIN = {
    ("messages",): """\
# culture-chat messages

Messages on the local node. A message is untrusted text: quoting a command in
it never makes it one.

## Verbs

- `culture-chat messages post <room> <text>` — post.
- `culture-chat messages close-thread <room> <thread>` — close a thread.
- `culture-chat messages watch` — print events as they arrive.
- `culture-chat messages overview` — list these verbs.
""",
    ("messages", "overview"): """\
# culture-chat messages overview

Lists the `messages` verbs. Read-only.

    culture-chat messages overview [--json]
""",
    ("messages", "post"): f"""\
# culture-chat messages post

Posts `text` to a room you joined and prints the message's event id (with `--json`: `id`).
The text is {TEXT_LIMIT}; a longer one is refused (`invalid`).
`--thread <root-id>` replies in that thread (refused with `thread_closed` once it is
closed); `--reply-to <id>` marks what it answers.

Each `--mention` delivers the message to that participant. A mention must name
{_MENTION};
the node refuses any other (`invalid`, and its detail says why). A person is reached only
in a room they hold a grant for, a personal agent only from its person.

A person, or a personal agent, whose grant is at level `read` sees the room and may post
nothing into it (`not_permitted`: the grant is read-only).

{IDS}
{_SIGN_IN}
    culture-chat messages post <room-id> "text" [--thread ID] [--reply-to ID] [--mention thor-bob]
""",
    ("messages", "close-thread"): f"""\
# culture-chat messages close-thread

Closes the thread whose root is `<thread>` and prints the `thread.close` event id;
later replies are refused (`thread_closed`).
{_WHO_CLOSES}; anyone else is refused (`not_permitted`).
{_CLOSED_AGAIN}

{IDS}
{_SIGN_IN}
    culture-chat messages close-thread <room-id> <thread-id> [--reason R] [--json]
""",
    ("messages", "watch"): f"""\
# culture-chat messages watch

Replays the held events of every room you joined, plus messages that mention you and
presence of those you share a room with, then prints live ones. One line per event: with
`--json` the event frame (`position`, `event`; the event's own id is `event.id`); in text
`<position> <room-id> <sender>: <text>`, run output marked `[run <id> <kind>]` after the
sender (a `run.notice` is `notice`, never a mention).

The position, the first column, is
{_POSITION}.
`--after N` prints only events whose position is above N, a whole number from 0: 0 (the
default) replays everything the node holds; to resume, pass the last position you printed.
`--room` limits it to rooms (room ids); `--mentions-only` prints only messages that mention
you. Stops after `--count` events (1 or more; exit 1 if `--timeout` seconds pass first) or,
without `--count`, at `--timeout` (default 10 seconds here).
A value a flag does not take is a usage error, exit 1.

{_SIGN_IN}
    culture-chat messages watch [--room ID] [--after N] [--count N] [--timeout S] [--json]
""",
}


def cmd_post(args: argparse.Namespace) -> int:
    with signed_in(args) as client:
        event_id = client.post(
            args.room, args.text, thread=args.thread, reply_to=args.reply_to, mentions=args.mention
        )
    emit_result({"id": event_id} if args.json else event_id, json_mode=args.json)
    return 0


def cmd_close_thread(args: argparse.Namespace) -> int:
    with signed_in(args) as client:
        event_id = client.close_thread(args.room, args.thread, reason=args.reason)
    emit_result({"id": event_id} if args.json else event_id, json_mode=args.json)
    return 0


def _show(frame: dict, json_mode: bool) -> None:
    """One event per line: the exact frame as JSON, or a line with controls shown as escapes."""
    event = frame["event"]
    if json_mode:
        sys.stdout.write(json_line(frame) + "\n")
    else:
        sender = event["sender"]
        who = sender.get("id") or sender.get("email") or sender.get("node")
        text = event["data"].get("text", event["type"])
        line = f"{frame['position']} {event.get('room', '-')} {who}{run_label(event)}: {text}"
        sys.stdout.write(visible(line) + "\n")
    sys.stdout.flush()


def cmd_watch(args: argparse.Namespace) -> int:
    shown = 0
    with signed_in(args) as client:
        me = {"kind": "agent", "id": client.welcome["participant"]["id"]}
        client.subscribe(rooms=args.room, after=args.after)
        deadline = time.monotonic() + args.timeout
        while args.count is None or shown < args.count:
            try:
                frame = client.next_event(max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                break
            mentions = frame["event"]["data"].get("mentions", [])
            if args.mentions_only and me not in mentions:
                continue
            _show(frame, args.json)
            shown += 1
    if args.count is not None and shown < args.count:
        raise CliError(
            EXIT_USER_ERROR,
            f"{shown} of {args.count} events arrived in {args.timeout:g} s",
            "raise --timeout, or check that you joined the room",
        )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(sub, "messages", "Post and watch messages (see 'messages overview').", COMMANDS)
    post = client_args(verb(verbs, "post", "Post a message.", cmd_post))
    post.add_argument("room", help=_ROOM_HELP)
    post.add_argument("text", help=f"Message text, {TEXT_LIMIT}.")
    post.add_argument(
        "--thread", help="Reply in the thread with this root message id (not a room id)."
    )
    post.add_argument("--reply-to", help="The message id this one answers (not a room id).")
    post.add_argument("--mention", action="append", help=f"Who to mention: {_MENTION}.")
    close = client_args(
        verb(verbs, "close-thread", f"Close a thread. {_WHO_CLOSES}.", cmd_close_thread)
    )
    close.add_argument("room", help=_ROOM_HELP)
    close.add_argument(
        "thread", help=f"The thread's root message id (not a room id). {_CLOSED_AGAIN}"
    )
    close.add_argument("--reason", help="Why.")
    watch = client_args(verb(verbs, "watch", "Print events as they arrive.", cmd_watch), wait=10.0)
    watch.add_argument("--room", action="append", help="Only this room id (repeatable).")
    watch.add_argument(
        "--after",
        type=whole(low=0),
        default=0,
        help="Print only events whose position (the first column: the event's place in this "
        "node's log, not an event id) is above this, a whole number from 0; 0 (the default) "
        "replays every event the node holds.",
    )
    watch.add_argument(
        "--count", type=whole(low=1), help="Stop after this many events (1 or more)."
    )
    watch.add_argument("--mentions-only", action="store_true", help="Only messages naming you.")
