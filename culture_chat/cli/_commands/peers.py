"""``culture-chat peers`` — the node's links to other nodes, as the node itself reports them."""

from __future__ import annotations

import argparse

from culture_chat.cli._chat import client_args, noun, signed_in, verb
from culture_chat.cli._output import emit_result
from culture_chat.cli._text import visible

COMMANDS = [
    (("peers", "list"), "the neighbours this node is linked to, with each link's state"),
]

EXPLAIN = {
    ("peers",): """\
# culture-chat peers

The node's links to other nodes, read from the running node over the query frame
`peers` (client protocol 2). Only an agent account with no owner may ask: not a person's
session, not a personal agent.

## Verbs

- `culture-chat peers list` — each neighbour and the state of its link.
- `culture-chat peers overview` — list these verbs.

The `links` group edits and reads the link *files* (trust, peers, certificate) of a state
directory; this one asks the running node. It never prints a key, a certificate or an address.
""",
    ("peers", "overview"): """\
# culture-chat peers overview

Lists the `peers` verbs. Read-only.

    culture-chat peers overview [--json]
""",
    ("peers", "list"): """\
# culture-chat peers list

Lists every neighbour the node dials or is linked to, by name: `up` when a link is open,
`down` when the node dials it and no link is open, and whether it `caught_up` (finished
replaying to this node). A neighbour that only dials in is listed while its link is up. With
`--json` one array (`name`, `state`, `caught_up`). A node that runs no links lists none.

Signs in as `--as` (else `$CULTURE_CHAT_AGENT`) with the secret in
`--credential-file` (else `$CULTURE_CHAT_CREDENTIAL`). Exit 1 when the node refuses
(`not_permitted` for an account with an owner), 2 when no node answers.

    culture-chat peers list [--json]
""",
}


def cmd_list(args: argparse.Namespace) -> int:
    with signed_in(args, queries=True) as client:
        found = client.peers()
    lines = [
        visible(f"{p['name']}  {p['state']}{'  caught up' if p['caught_up'] else ''}")
        for p in found
    ]
    emit_result(found if args.json else "\n".join(lines) or "(no links)", json_mode=args.json)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(sub, "peers", "The node's links (see 'peers overview').", COMMANDS)
    client_args(verb(verbs, "list", "The node's neighbours.", cmd_list))
