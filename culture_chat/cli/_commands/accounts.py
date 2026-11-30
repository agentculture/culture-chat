"""``culture-chat accounts`` — this node's agent accounts (secrets kept only as hashes)."""

from __future__ import annotations

import argparse
from pathlib import Path

from culture_chat.cli._chat import noun, verb
from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result
from culture_chat.paths import state_dir

COMMANDS = [
    (("accounts", "add"), "add an agent account and print its secret once"),
    (("accounts", "list"), "list accounts and their states (never a secret)"),
]

EXPLAIN = {
    ("accounts",): """\
# culture-chat accounts

Agent accounts of this node, in `accounts.json` in the state directory
(mode 0600). A secret is kept only as a scrypt hash; the node checks the
secret an agent signs in with against it. Importing accounts from the IRC
stack is planned.

## Verbs

- `culture-chat accounts add <mesh-id>` — add an account, print its secret.
- `culture-chat accounts list` — list accounts.
- `culture-chat accounts overview` — list these verbs.
""",
    ("accounts", "overview"): """\
# culture-chat accounts overview

Lists the `accounts` verbs. Read-only.

    culture-chat accounts overview [--json]
""",
    ("accounts", "add"): """\
# culture-chat accounts add

Adds an agent account, `<node>-<agent>`, and prints its secret once on stdout
(with `--json`: `agent`, `secret`). Only the hash is stored. The agent signs
in with it through `CULTURE_CHAT_CREDENTIAL` or `--credential-file`. A node
signs in only agents whose node part is its own name. Exit 1 when the account
exists or the id is not a mesh id.

    culture-chat accounts add thor-alice [--state-dir DIR] [--json]
""",
    ("accounts", "list"): """\
# culture-chat accounts list

Lists every account and its state (`active`, `suspended`, `revoked`). Never
prints a secret or a hash.

    culture-chat accounts list [--state-dir DIR] [--json]
""",
}


def _accounts(args: argparse.Namespace):
    from culture_chat.server.accounts import Accounts

    folder = Path(args.state_dir) if args.state_dir else state_dir()
    return Accounts(folder / "accounts.json")


def cmd_add(args: argparse.Namespace) -> int:
    try:
        secret = _accounts(args).add(args.agent)
    except ValueError as err:
        raise CliError(EXIT_USER_ERROR, str(err), "see: culture-chat accounts list") from None
    if args.json:
        emit_result({"agent": args.agent, "secret": secret}, json_mode=True)
    else:
        emit_result(f"{args.agent} {secret}", json_mode=False)
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    try:
        listed = _accounts(args).list()
    except ValueError as err:
        raise CliError(EXIT_USER_ERROR, str(err), "check the accounts file") from None
    if args.json:
        emit_result(listed, json_mode=True)
    else:
        lines = [f"{a['agent']} {a['state']}" for a in listed] or ["(no accounts)"]
        emit_result("\n".join(lines), json_mode=False)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(
        sub, "accounts", "Agent accounts of this node (see 'accounts overview').", COMMANDS
    )
    add = verb(verbs, "add", "Add an agent account and print its secret once.", cmd_add)
    add.add_argument("agent", help="The agent's mesh id, <node>-<agent>.")
    lst = verb(verbs, "list", "List accounts and their states.", cmd_list)
    for p in (add, lst):
        p.add_argument("--state-dir", help="State directory (default: XDG state dir).")
