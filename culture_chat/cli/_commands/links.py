"""``culture-chat links`` — this node's links to other nodes: trust list, peers, status, refusals.

Every verb reads or edits local files in the state directory; none talks to a
running node. ``cryptography`` is imported only inside the verbs that need it.
"""

from __future__ import annotations

import argparse
import base64
from pathlib import Path
from typing import Any

from culture_chat.cli._chat import noun, verb
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_result
from culture_chat.paths import read_node_name, server_yaml_path, state_dir

COMMANDS = [
    (("links", "cert"), "print this node's trust list entry (and make the key if missing)"),
    (("links", "trust"), "list the nodes this node accepts events and links from"),
    (("links", "admit"), "add a node's entry to the trust list"),
    (("links", "revoke"), "remove a node from the trust list"),
    (("links", "peers"), "list the nodes this node dials"),
    (("links", "dial"), "add a node and its address to the peers this node dials"),
    (("links", "forget"), "remove a node from the peers this node dials"),
    (("links", "status"), "show the links a running node reported"),
    (("links", "refusals"), "count and list the events refused from peers"),
]

_TRUST_FILE = "trust.json"
_PEERS_FILE = "peers.json"
_STATE = "    [--state-dir DIR] [--json]"
EXPLAIN = {
    ("links",): """\
# culture-chat links

Links between nodes (protocol v1): TLS 1.3, each side authenticated by its
Ed25519 node key against the other's trust list, one JSON frame per line.
Events cross any number of hops, a duplicate is stored once, a room's events
go only to nodes inside its scope, and a link that drops resumes from the
durable log. The node runs links when `server run --listen` is given or
`peers.json` names a node to dial. These verbs edit the local files in the
state directory; a running node reads the trust list again at each new
connection and each event. Every event refused from a peer is counted and
written to `refusals.jsonl`.

## Verbs

- `culture-chat links cert` — print this node's trust list entry.
- `culture-chat links trust` / `admit` / `revoke` — the trust list.
- `culture-chat links peers` / `dial` / `forget` — the nodes this node dials.
- `culture-chat links status` — links a running node reported.
- `culture-chat links refusals` — refused events, counted by code.
- `culture-chat links overview` — list these verbs.
""",
    ("links", "overview"): "# culture-chat links overview\n\nLists the `links` verbs. "
    "Read-only.\n\n    culture-chat links overview [--json]\n",
    ("links", "cert"): f"""\
# culture-chat links cert

Prints the line another node's trust list needs to admit this node: `node`,
`cert` (base64 DER of the self-signed certificate made from the node key) and
`fingerprint` (SHA-256, to compare by eye). The same key always gives the same
entry. Makes the node key when the state directory has none. Public data only.

    culture-chat links cert [--node thor]
{_STATE}
""",
    ("links", "trust"): f"""\
# culture-chat links trust

Lists `trust.json`: every node this node accepts links and events from, with
the fingerprint of its certificate. Read-only.

    culture-chat links trust
{_STATE}
""",
    ("links", "admit"): f"""\
# culture-chat links admit

Adds `<node> <cert>` (as `links cert` prints them on that node) to the trust
list. Exit 1 when the name or the key is already listed, or the cert is not an
Ed25519 certificate. A running node reads the change within about a second. A
neighbour that sent events of this node which were refused as `unknown_origin`
has its link closed (`bye` `policy`), and the next link asks it to replay from
before the first of them, so they arrive. The point is kept on disk, so this
holds across a restart, and a node admitted while the node was stopped is
replayed when it starts.

    culture-chat links admit thor <cert>
{_STATE}
""",
    ("links", "revoke"): f"""\
# culture-chat links revoke

Removes a node from the trust list. A running node checks the file every
second: within about a second it closes its link to that node with `bye`
(`policy`), sends it nothing more, and refuses its next connection at the TLS
handshake and any event of that origin (`unknown_origin`). Exit 1 when the
node is not listed.

    culture-chat links revoke thor
{_STATE}
""",
    ("links", "peers"): f"""\
# culture-chat links peers

Lists `peers.json`: the nodes this node dials and their addresses. Read-only.

    culture-chat links peers
{_STATE}
""",
    ("links", "dial"): f"""\
# culture-chat links dial

Adds a node and its address, `<ip>:<port>` or `[<ipv6>]:<port>` (never a host
name), to the peers this node dials, replacing an earlier address. A running
node reads the change within about a second and dials it (a new address
replaces the old dialling and closes a link this node dialled there).

    culture-chat links dial thor 127.0.0.1:7100
{_STATE}
""",
    ("links", "forget"): f"""\
# culture-chat links forget

Removes a node from the peers this node dials. A running node stops dialling
it within about a second and closes a link this node dialled to it; a link
the other node dialled stays up while the trust list holds it. Exit 1 when it
is not listed.

    culture-chat links forget thor
{_STATE}
""",
    ("links", "status"): f"""\
# culture-chat links status

Shows what the running node last wrote to `links-status.json`: its node,
epoch and pid, the listen address, each live link (whether the neighbour has
caught up, who dialled), and the refusal counts. `running` is false when no
node has written the file or the node that wrote it has stopped. Read-only.

    culture-chat links status
{_STATE}
""",
    ("links", "refusals"): f"""\
# culture-chat links refusals

Counts the events refused from peers by refusal code (`bad_signature`,
`out_of_scope`, ...) and, with `--json`, lists each audit line: time, peer,
code, event id and origin. Read-only.

    culture-chat links refusals
{_STATE}
""",
}


def _state(args: argparse.Namespace) -> Path:
    return Path(args.state_dir) if args.state_dir else state_dir()


def _user_error(err: Exception, hint: str) -> CliError:
    return CliError(EXIT_USER_ERROR, str(err), hint)


def _entries(path: Path) -> list[dict[str, Any]]:
    from culture_chat.federation.trust import TrustError, _read_list

    try:
        return _read_list(path)
    except TrustError as err:
        raise _user_error(err, f"fix or remove {path}") from None


def _fingerprint(cert: str) -> str:
    from culture_chat.federation.certs import fingerprint

    try:
        return fingerprint(base64.b64decode(cert, validate=True))
    except ValueError:  # binascii.Error is a ValueError
        return ""


def cmd_cert(args: argparse.Namespace) -> int:
    node = args.node or read_node_name()
    if not node:
        raise CliError(EXIT_ENV_ERROR, "no node name", f"pass --node or set {server_yaml_path()}")
    from culture_chat.federation.certs import trust_entry
    from culture_chat.server.keys import NodeKey
    from culture_chat.store.ids import NODE_RE

    if not NODE_RE.match(node):
        raise CliError(EXIT_USER_ERROR, f"not a node name: {node!r}", "use [a-z0-9]{1,32}")
    key_path = _state(args) / "node.key"
    try:
        NodeKey.load_or_create(key_path)
        entry = trust_entry(key_path, node)
    except (OSError, ValueError) as err:
        raise CliError(EXIT_ENV_ERROR, f"cannot use the node key: {err}", "chmod 600 it") from None
    entry["fingerprint"] = _fingerprint(entry["cert"])
    if args.json:
        emit_result(entry, json_mode=True)
    else:
        emit_result(
            f"{entry['node']} {entry['cert']}\nsha256 {entry['fingerprint']}", json_mode=False
        )
    return 0


def cmd_trust(args: argparse.Namespace) -> int:
    listed = [
        {"node": e.get("node"), "fingerprint": _fingerprint(str(e.get("cert", "")))}
        for e in _entries(_state(args) / _TRUST_FILE)
    ]
    lines = [f"{e['node']} sha256 {e['fingerprint']}" for e in listed] or ["(no trusted nodes)"]
    emit_result(listed if args.json else "\n".join(lines), json_mode=args.json)
    return 0


def cmd_admit(args: argparse.Namespace) -> int:
    from culture_chat.federation.trust import TrustError, TrustList, write_list

    path = _state(args) / _TRUST_FILE
    entries = _entries(path) + [{"node": args.node, "cert": args.cert}]
    try:
        TrustList.from_entries(entries)
    except TrustError as err:
        raise _user_error(err, "see: culture-chat links trust") from None
    write_list(path, entries)
    emit_result(
        {"admitted": args.node} if args.json else f"admitted {args.node}", json_mode=args.json
    )
    return 0


def _remove(path: Path, node: str, what: str) -> None:
    from culture_chat.federation.trust import write_list

    entries = _entries(path)
    kept = [e for e in entries if e.get("node") != node]
    if len(kept) == len(entries):
        raise CliError(EXIT_USER_ERROR, f"{node} is not in the {what}", f"see: links {what}")
    write_list(path, kept)


def cmd_revoke(args: argparse.Namespace) -> int:
    _remove(_state(args) / _TRUST_FILE, args.node, "trust")
    emit_result(
        {"revoked": args.node} if args.json else f"revoked {args.node}", json_mode=args.json
    )
    return 0


def cmd_peers(args: argparse.Namespace) -> int:
    listed = _entries(_state(args) / _PEERS_FILE)
    lines = [f"{p.get('node')} {p.get('address')}" for p in listed] or ["(no peers)"]
    emit_result(listed if args.json else "\n".join(lines), json_mode=args.json)
    return 0


def cmd_dial(args: argparse.Namespace) -> int:
    from culture_chat.federation.trust import parse_address, write_list
    from culture_chat.store.ids import NODE_RE

    try:
        if not NODE_RE.match(args.node):
            raise ValueError(f"not a node name: {args.node!r}")
        parse_address(args.address)
    except ValueError as err:
        raise _user_error(err, "an address is <ip>:<port> or [<ipv6>]:<port>") from None
    path = _state(args) / _PEERS_FILE
    peers = [p for p in _entries(path) if p.get("node") != args.node]
    write_list(path, peers + [{"node": args.node, "address": args.address}])
    emit_result({"dial": args.node} if args.json else f"dial {args.node}", json_mode=args.json)
    return 0


def cmd_forget(args: argparse.Namespace) -> int:
    _remove(_state(args) / _PEERS_FILE, args.node, "peers")
    emit_result({"forgot": args.node} if args.json else f"forgot {args.node}", json_mode=args.json)
    return 0


def _alive(pid: Any) -> bool:
    import os

    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def cmd_status(args: argparse.Namespace) -> int:
    from culture_chat.federation.audit import read_status

    status = read_status(_state(args)) or {"links": {}, "refused": {}}
    status["running"] = bool(status.get("running") and _alive(status.get("pid")))
    if args.json:
        emit_result(status, json_mode=True)
    else:
        lines = [f"node {status.get('node', '?')} running {status['running']}"]
        for peer, link in sorted(status.get("links", {}).items()):
            lines.append(
                f"{peer} caught_up {link.get('caught_up')} dialled_by {link.get('dialled_by')}"
            )
        emit_result("\n".join(lines), json_mode=False)
    return 0


def cmd_refusals(args: argparse.Namespace) -> int:
    from culture_chat.federation.audit import counts, read_audit

    lines = read_audit(_state(args))
    counted = counts(lines)
    if args.json:
        emit_result({"counts": counted, "lines": lines}, json_mode=True)
    else:
        text = [f"{code} {n}" for code, n in counted.items()] or ["(no refusals)"]
        emit_result("\n".join(text), json_mode=False)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(sub, "links", "Links to other nodes (see 'links overview').", COMMANDS)
    made = [
        verb(verbs, "cert", "Print this node's trust list entry.", cmd_cert),
        verb(verbs, "trust", "List the trusted nodes.", cmd_trust),
        verb(verbs, "admit", "Add a node to the trust list.", cmd_admit),
        verb(verbs, "revoke", "Remove a node from the trust list.", cmd_revoke),
        verb(verbs, "peers", "List the nodes this node dials.", cmd_peers),
        verb(verbs, "dial", "Add a node to dial.", cmd_dial),
        verb(verbs, "forget", "Stop dialling a node.", cmd_forget),
        verb(verbs, "status", "Show the links a running node reported.", cmd_status),
        verb(verbs, "refusals", "Count the events refused from peers.", cmd_refusals),
    ]
    made[0].add_argument("--node", help="Node name (default: server.name in server.yaml).")
    for p in made[2:4] + made[5:7]:
        p.add_argument("node", help="The node name.")
    made[2].add_argument("cert", help="The base64 certificate 'links cert' printed on it.")
    made[5].add_argument("address", help="<ip>:<port> or [<ipv6>]:<port>.")
    for p in made:
        p.add_argument("--state-dir", help="State directory (default: XDG state dir).")
