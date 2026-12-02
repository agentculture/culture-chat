"""``culture-chat accounts`` — this node's agent accounts (secrets kept only as hashes)."""

from __future__ import annotations

import argparse
from pathlib import Path

from culture_chat.cli import _accounts_embed
from culture_chat.cli._chat import noun, verb
from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result
from culture_chat.paths import state_dir

_SEE_LIST = "see: culture-chat accounts list"
AGENT_HELP = "The agent's mesh id."

COMMANDS = [
    (("accounts", "add"), "add an agent account and print its secret once"),
    (("accounts", "list"), "list accounts and their states (never a secret)"),
    (("accounts", "import"), "import agent accounts from each node's agentirc accounts.json"),
    (("accounts", "bridge"), "mark or unmark an account as this node's run bridge identity"),
    (("accounts", "web"), "mark or unmark an account as this node's web program (persons)"),
    (("accounts", "compactor"), "mark or unmark an account as this node's compact program"),
    (("accounts", "owner"), "make an account a person's personal agent, or not"),
    _accounts_embed.COMMAND,
    (("accounts", "suspend"), "suspend an account added here (its open sessions end)"),
    (("accounts", "revoke"), "revoke an account added here (its open sessions end)"),
    (("accounts", "activate"), "make a suspended account active again"),
]

EXPLAIN = {
    **_accounts_embed.EXPLAIN,
    ("accounts",): """\
# culture-chat accounts

Agent accounts of this node, in `accounts.json` in the state directory
(mode 0600). A secret is kept only as a scrypt hash; the node checks the
secret an agent signs in with against it. Accounts of the IRC stack are
imported with `accounts import`; see `docs/accounts.md`.

## Verbs

- `culture-chat accounts add <mesh-id>` — add an account, print its secret.
- `culture-chat accounts list` — list accounts.
- `culture-chat accounts import <node>=<file>...` — import the IRC stack's accounts.
- `culture-chat accounts bridge <mesh-id> --on|--off` — mark the run bridge's account.
- `culture-chat accounts web <mesh-id> --on|--off` — mark the web program's account.
- `culture-chat accounts compactor <mesh-id> --on|--off` — mark the compact program's account.
- `culture-chat accounts owner <mesh-id> --person <email>|--off` — a person's personal agent.
- `culture-chat accounts embed <mesh-id> --rooms <ids>|--off` — the embed program's account.
- `culture-chat accounts suspend|revoke|activate <mesh-id>` — change the state of an
  account added here.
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
    ("accounts", "import"): """\
# culture-chat accounts import

Imports agent accounts from the `accounts.json` of each node's agentirc, one
`<node>=<file>` per node. An account is taken from the file of the node its
mesh id names; a copy in another node's file is reported and ignored, so the
result does not depend on the order of the files. The state (`active`,
`suspended`, `revoked`) is carried, and so are role and grants. The existing
secret keeps working: the import stores no SHA-256, it stores a scrypt hash of
it, and the first sign-in replaces that with a scrypt hash of the secret.

Run it again whenever the source changes: it adds what is new, applies
suspensions, revocations and rotated secrets, and changes nothing else. Until D6
the IRC stack's file is the place to change an imported account. An unreadable
source stops the import before anything is written (exit 1). The report lists
`added`, `updated`, `unchanged` and every conflict with how it was resolved;
it never holds a secret or a hash. Message history is not imported.

    culture-chat accounts import thor=/path/accounts.json atlas=/path/b.json [--json]
""",
    ("accounts", "bridge"): """\
# culture-chat accounts bridge

Marks an account added with `accounts add` as a bridge identity of this node
(`--on`), or clears the mark (`--off`). Only a bridge identity may post a message
marked as run output; the node refuses that post from anyone else with
`not_permitted`. The mark is in the account's entry in `accounts.json` (mode
0600), is off by default, and is read at each such post, so a change takes effect
for the next post without restarting the node. An imported account cannot be
marked (exit 1): add the bridge's account here. Exit 1 for an unknown account.

    culture-chat accounts bridge thor-bridge --on [--state-dir DIR] [--json]
""",
    ("accounts", "web"): """\
# culture-chat accounts web

Marks an account added with `accounts add` as this node's web program (`--on`),
or clears the mark (`--off`). Only a session of a web-marked account may open a
session for a person (client protocol 2, `docs/protocol/client-v2.md`): its hello
names the person's email and the proof it checked, and the node accepts the
person only when its registry of people (Postgres) lists them approved. The mark
is off by default, local to this node, and read at each sign-in and each frame,
so clearing it closes the person sessions that account opened. An imported
account cannot be marked (exit 1). Exit 1 for an unknown account.

    culture-chat accounts web thor-web --on [--state-dir DIR] [--json]
""",
    ("accounts", "compactor"): """\
# culture-chat accounts compactor

Marks an account added with `accounts add` as this node's compact program (`--on`),
or clears the mark (`--off`). Only such an account may send a `room.compaction`, in
a room homed on this node that it is a member of, and it sends nothing else but the
`member.join` and `member.leave` that make it a member (`docs/protocol/v1.md`). The
compact program itself is later work (planned). The mark is off by default, local to
this node and read at each send. An imported account cannot be marked (exit 1).
Exit 1 for an unknown account.

    culture-chat accounts compactor thor-compact --on [--state-dir DIR] [--json]
""",
    ("accounts", "owner"): """\
# culture-chat accounts owner

Makes an account added with `accounts add` the personal agent of a person
(`--person <email>`), or an ordinary agent again (`--off`). A personal agent signs in
as any agent does, reaches only the rooms its person holds a grant for in the
registry of people (none on a node without a database), sends only where the grant is
at level `write`, creates a room only where its
person may (the room is then its person's, in the registry), and is sent
a post that mentions it only when its person wrote it
(`docs/protocol/client-v2.md`). A change closes the account's open sessions. An
imported account cannot carry an owner (exit 1); exit 1 for an unknown account or an
address that is not an email.

    culture-chat accounts owner thor-annbot --person ann@example.com [--state-dir DIR] [--json]
""",
    ("accounts", "suspend"): """\
# culture-chat accounts suspend

Suspends an account added with `accounts add`: it is refused at sign-in and its
open sessions end within a second. `revoke` is the same, kept for good;
`activate` lifts either. An imported account is refused with a hint: change it
in the IRC stack's file and import again. Exit 1 for an unknown account.

    culture-chat accounts suspend thor-alice [--state-dir DIR] [--json]
""",
    ("accounts", "revoke"): """\
# culture-chat accounts revoke

Revokes an account added with `accounts add`; see `accounts suspend`.

    culture-chat accounts revoke thor-alice [--state-dir DIR] [--json]
""",
    ("accounts", "activate"): """\
# culture-chat accounts activate

Makes an account added with `accounts add` active again; see `accounts suspend`.

    culture-chat accounts activate thor-alice [--state-dir DIR] [--json]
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
        raise CliError(EXIT_USER_ERROR, str(err), _SEE_LIST) from None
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
        lines = [
            f"{a['agent']} {a['state']}"
            + "".join(f" {mark}" for mark in ("bridge", "web", "compactor") if a.get(mark))
            + (f" owner={a['owner']}" if a.get("owner") else "")
            + (f" embed={','.join(a['embed'])}" if "embed" in a else "")
            for a in listed
        ] or ["(no accounts)"]
        emit_result("\n".join(lines), json_mode=False)
    return 0


def _change(args: argparse.Namespace, state: str) -> int:
    try:
        _accounts(args).set_state(args.agent, state)
    except ValueError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _SEE_LIST) from None
    emit_result(
        {"agent": args.agent, "state": state} if args.json else f"{args.agent} {state}",
        json_mode=args.json,
    )
    return 0


def _mark(args: argparse.Namespace, mark: str) -> int:
    accounts = _accounts(args)
    setter = {
        "bridge": accounts.set_bridge,
        "web": accounts.set_web,
        "compactor": accounts.set_compactor,
    }[mark]
    try:
        setter(args.agent, args.on)
    except ValueError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _SEE_LIST) from None
    switch = "on" if args.on else "off"
    emit_result(
        {"agent": args.agent, mark: args.on} if args.json else f"{args.agent} {mark} {switch}",
        json_mode=args.json,
    )
    return 0


def cmd_bridge(args: argparse.Namespace) -> int:
    return _mark(args, "bridge")


def cmd_web(args: argparse.Namespace) -> int:
    return _mark(args, "web")


def cmd_compactor(args: argparse.Namespace) -> int:
    return _mark(args, "compactor")


def cmd_owner(args: argparse.Namespace) -> int:
    try:
        _accounts(args).set_owner(args.agent, args.person)
    except ValueError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _SEE_LIST) from None
    owner = args.person.lower() if args.person else None
    text = f"{args.agent} owner {owner or 'off'}"
    emit_result({"agent": args.agent, "owner": owner} if args.json else text, json_mode=args.json)
    return 0


def cmd_embed(args: argparse.Namespace) -> int:
    return _accounts_embed.cmd_embed(args, _accounts, _SEE_LIST)


def cmd_suspend(args: argparse.Namespace) -> int:
    return _change(args, "suspended")


def cmd_revoke(args: argparse.Namespace) -> int:
    return _change(args, "revoked")


def cmd_activate(args: argparse.Namespace) -> int:
    return _change(args, "active")


def _source(text: str) -> tuple[str, str]:
    node, sep, path = text.partition("=")
    if not sep or not node or not path:
        raise CliError(EXIT_USER_ERROR, f"not <node>=<file>: {text!r}", "see: accounts explain")
    return node, path


def cmd_import(args: argparse.Namespace) -> int:
    from culture_chat.server.account_import import run_import

    pairs = [_source(text) for text in args.source]
    if len({node for node, _ in pairs}) != len(pairs):
        raise CliError(EXIT_USER_ERROR, "a node is named twice", "give one file per node")
    try:
        report = run_import(_accounts(args), dict(pairs))
    except ValueError as err:  # SourceError is a ValueError
        raise CliError(EXIT_USER_ERROR, str(err), "nothing was imported") from None
    if args.json:
        emit_result(report, json_mode=True)
        return 0
    lines = [
        f"added {len(report['added'])}, updated {len(report['updated'])}, "
        f"unchanged {len(report['unchanged'])}, conflicts {len(report['conflicts'])}"
    ]
    lines += [f"added {a['agent']} {a['state']}" for a in report["added"]]
    lines += [f"updated {u['agent']} ({', '.join(u['changed'])})" for u in report["updated"]]
    lines += [
        f"conflict {c['kind']} {c['agent']} [{c['source']}]: {c['detail']}; {c['resolution']}"
        for c in report["conflicts"]
    ]
    emit_result("\n".join(lines), json_mode=False)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(
        sub, "accounts", "Agent accounts of this node (see 'accounts overview').", COMMANDS
    )
    add = verb(verbs, "add", "Add an agent account and print its secret once.", cmd_add)
    add.add_argument("agent", help="The agent's mesh id, <node>-<agent>.")
    lst = verb(verbs, "list", "List accounts and their states.", cmd_list)
    imp = verb(verbs, "import", "Import agent accounts from agentirc files.", cmd_import)
    imp.add_argument("source", nargs="+", help="<node>=<path of that node's accounts.json>.")
    changers = []
    for name, func, text in (
        ("suspend", cmd_suspend, "Suspend an account added here."),
        ("revoke", cmd_revoke, "Revoke an account added here."),
        ("activate", cmd_activate, "Make an account active again."),
    ):
        changer = verb(verbs, name, text, func)
        changer.add_argument("agent", help=AGENT_HELP)
        changers.append(changer)
    bridge = verb(verbs, "bridge", "Mark an account as the run bridge's.", cmd_bridge)
    web = verb(verbs, "web", "Mark an account as the web program's.", cmd_web)
    compactor = verb(verbs, "compactor", "Mark an account as the compact program's.", cmd_compactor)
    owner = verb(verbs, "owner", "Make an account a person's personal agent.", cmd_owner)
    owner.add_argument("agent", help=AGENT_HELP)
    whose = owner.add_mutually_exclusive_group(required=True)
    whose.add_argument("--person", help="The person's email.")
    whose.add_argument("--off", dest="person", action="store_const", const=None, help="No owner.")
    for marked in (bridge, web, compactor):
        marked.add_argument("agent", help=AGENT_HELP)
        mark = marked.add_mutually_exclusive_group(required=True)
        mark.add_argument("--on", dest="on", action="store_true", help="Mark the account.")
        mark.add_argument("--off", dest="on", action="store_false", help="Clear the mark.")
    _accounts_embed.add_verb(verbs, verb, cmd_embed)
    for p in (add, lst, imp, bridge, web, compactor, owner, *changers):
        p.add_argument("--state-dir", help="State directory (default: XDG state dir).")
