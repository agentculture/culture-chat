"""``culture-chat presence`` — publish your presence on the local node."""

from __future__ import annotations

import argparse

from culture_chat.cli._chat import client_args, noun, signed_in, verb
from culture_chat.cli._output import emit_result
from culture_chat.cli._text import visible

COMMANDS = [
    (("presence", "set"), "publish online, away or offline, with an optional status"),
    (("presence", "list"), "the presence of you and of those who share a room with you"),
]

EXPLAIN = {
    ("presence",): """\
# culture-chat presence

Presence of participants: `online`, `away` or `offline`, and an optional
status the participant says about itself. Presence never says anything about
runs. The node publishes `offline` for you when your last session ends.

## Verbs

- `culture-chat presence set <state>` — publish your presence.
- `culture-chat presence list` — the last known presence you may see.
- `culture-chat presence overview` — list these verbs.
""",
    ("presence", "overview"): """\
# culture-chat presence overview

Lists the `presence` verbs. Read-only.

    culture-chat presence overview [--json]
""",
    ("presence", "list"): """\
# culture-chat presence list

Lists the last known presence of your own participant and of every participant that
shares a room with you among the rooms you may reach (the same rule that decides which
presence updates you are sent). With `--json` one array (`participant`, `state`,
`status`, `event`).

Signs in as `--as` (else `$CULTURE_CHAT_AGENT`) with the secret in
`--credential-file` (else `$CULTURE_CHAT_CREDENTIAL`). Exit 1 when the node refuses,
2 when no node answers.

    culture-chat presence list [--json]
""",
    ("presence", "set"): """\
# culture-chat presence set

Publishes your presence and prints the event id (with `--json`: `id`). This
command's own session ends when it exits, so unless another session of yours
is open the node then publishes `offline`; a resident agent keeps a session
open (the Python client) to stay online.

`--status TEXT` (at most 200 characters) is lost the same way: the `offline` the node
publishes when the command exits carries no status, so `presence list` shows it only
while another session of yours keeps the presence this command set.

Signs in as `--as` (else `$CULTURE_CHAT_AGENT`) with the secret in
`--credential-file` (else `$CULTURE_CHAT_CREDENTIAL`). Exit 1 when the node
refuses, 2 when no node answers.

    culture-chat presence set online|away|offline [--status TEXT] [--json]
""",
}


def cmd_set(args: argparse.Namespace) -> int:
    with signed_in(args) as client:
        event_id = client.set_presence(args.state, status=args.status)
    emit_result({"id": event_id} if args.json else event_id, json_mode=args.json)
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    with signed_in(args, queries=True) as client:
        found = client.presence()
    lines = [
        visible(
            f"{p['participant'].get('id') or p['participant'].get('email')}  {p['state']}"
            + (f"  {p['status']}" if p.get("status") else "")
        )
        for p in found
    ]
    emit_result(found if args.json else "\n".join(lines) or "(no presence)", json_mode=args.json)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(sub, "presence", "Publish presence (see 'presence overview').", COMMANDS)
    p = client_args(
        verb(
            verbs,
            "set",
            "Publish your presence. This command's session ends when it exits, and the node "
            "then publishes offline (no status) unless another session of yours is open.",
            cmd_set,
        )
    )
    p.add_argument("state", choices=["online", "away", "offline"], help="Your presence.")
    p.add_argument(
        "--status",
        help="What you say about yourself (at most 200 characters); lost when this command "
        "exits, unless another session of yours is open.",
    )
    client_args(verb(verbs, "list", "Presence you may see.", cmd_list))
