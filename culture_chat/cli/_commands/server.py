"""``culture-chat server`` — run this machine's node in the foreground."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from culture_chat.cli._chat import noun, verb
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.paths import read_node_name, server_yaml_path, socket_path, state_dir

COMMANDS = [
    (("server", "run"), "run this machine's node in the foreground until SIGTERM"),
]

EXPLAIN = {
    ("server",): """\
# culture-chat server

The chat node of this machine: one program per node (link protocol 1, client
protocol 1 and 2). It keeps the node's Ed25519 key, its durable store and its
agent accounts in the state directory, and listens on a Unix socket for local
clients. It makes no model call and opens no IRC connection. Links to other
nodes are off unless configured (see `culture-chat explain links`). With a
database (`CULTURE_CHAT_PG_DSN`) it also opens sessions for people, through an
account with the web mark (see `culture-chat explain accounts web`).

## Verbs

- `culture-chat server run` — run the node in the foreground.
- `culture-chat server overview` — list these verbs.
""",
    ("server", "overview"): """\
# culture-chat server overview

Lists the `server` verbs. Read-only.

    culture-chat server overview [--json]
""",
    ("server", "run"): """\
# culture-chat server run

Runs the node in the foreground until SIGTERM or SIGINT, then exits 0.

- node name: `--node`, else `server.name` in `$CULTURE_SERVER_YAML` or
  `~/.culture/server.yaml` (the file the culture-agents core reads);
- socket: `--socket`, else `$CULTURE_CHAT_SOCKET`, else
  `$XDG_RUNTIME_DIR/culture-chat/node.sock`, else
  `${XDG_STATE_HOME:-~/.local/state}/culture-chat/node.sock` (mode 0600);
- state: `--state-dir`, else `$CULTURE_CHAT_STATE_DIR`, else
  `${XDG_STATE_HOME:-~/.local/state}/culture-chat` (mode 0700): `node.key`
  (made on first start, mode 0600), `node.db`, `accounts.json`.

- links: `--listen <ip>:<port>`, else `$CULTURE_CHAT_LINK_LISTEN`, accepts
  links from the nodes in `trust.json`; the nodes in `peers.json` are dialled
  (see `culture-chat explain links`). Off when neither is set.
- people: `$CULTURE_CHAT_PG_DSN` (in a service, from `db.env`, mode 0600) names
  the chat's Postgres. The node migrates its schema and reads people and grants
  off its event loop into a copy, every 0.25 s; a web-marked account may then
  open a session for an approved person (`docs/protocol/client-v2.md`). Without
  it, a hello naming a person is refused with a message saying why, and
  everything else works as before. While Postgres cannot be read, open person
  sessions go on with the last copy for at most 10 minutes and new ones are
  refused; agents and links are never affected. `$CULTURE_CHAT_REGISTRY_REFRESH`
  and `$CULTURE_CHAT_REGISTRY_MAX_STALE` may shorten the 0.25 s (to at most 1 s)
  and the 10 minutes, for tests; a longer value is refused (exit 2).

Each start draws a new epoch and stores `node.start` first. When the socket
listens, one readiness line goes to stdout (with `--json`: `node`, `epoch`,
`socket`, `public_key`, and `listen` when links are on). Diagnostics go to
stderr. Exit 2 when the node cannot start: no node name, another node on the
same state, a live socket, a key file open to other users, or an invalid trust
list, peers file or listen address.

    culture-chat server run [--node thor] [--socket PATH] [--state-dir DIR]
                            [--listen 127.0.0.1:7100] [--json]
""",
}


def cmd_run(args: argparse.Namespace) -> int:
    node = args.node or read_node_name()
    if not node:
        raise CliError(
            EXIT_ENV_ERROR,
            "no node name",
            f"pass --node or set server.name in {server_yaml_path()}",
        )
    from culture_chat.server.main import Config, ServerError, serve
    from culture_chat.store.ids import NODE_RE

    if not NODE_RE.match(node):
        raise CliError(EXIT_USER_ERROR, f"not a node name: {node!r}", "use [a-z0-9]{1,32}")
    from culture_chat.db import DSN_ENV
    from culture_chat.server.registry import settings

    try:
        timings = settings(os.environ)
    except ValueError as err:
        raise CliError(EXIT_ENV_ERROR, str(err), "see: culture-chat explain server run") from None
    config = Config(
        node=node,
        socket=Path(args.socket) if args.socket else socket_path(),
        state=Path(args.state_dir) if args.state_dir else state_dir(),
        listen=args.listen or os.environ.get("CULTURE_CHAT_LINK_LISTEN") or None,
        database=os.environ.get(DSN_ENV, "").strip() or None,
        registry_settings=timings,
    )

    def ready(info: dict) -> None:
        if args.json:
            emit_result(dict(info, listening=True), json_mode=True)
        else:
            emit_result(f"node {info['node']} listening on {info['socket']}", json_mode=False)
        sys.stdout.flush()
        emit_diagnostic(f"culture-chat: node {info['node']} epoch {info['epoch']}; SIGTERM stops")

    try:
        serve(config, ready)
    except ServerError as err:
        raise CliError(EXIT_ENV_ERROR, str(err), "see: culture-chat explain server run") from None
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(sub, "server", "Run this machine's chat node (see 'server overview').", COMMANDS)
    p = verb(verbs, "run", "Run the node in the foreground until SIGTERM.", cmd_run)
    p.add_argument("--node", help="Node name (default: server.name in server.yaml).")
    p.add_argument("--socket", help="Unix socket path (default: XDG runtime or state dir).")
    p.add_argument("--state-dir", help="Key, store and accounts directory.")
    p.add_argument("--listen", help="Accept links from other nodes on <ip>:<port> (default: off).")
