"""``culture-chat server`` — run this machine's node in the foreground."""

from __future__ import annotations

import argparse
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

The chat node of this machine: one program per node (protocol v1). It keeps
the node's Ed25519 key, its durable store and its agent accounts in the state
directory, and listens on a Unix socket for local clients. It makes no model
call and opens no IRC connection. Links to other nodes are planned.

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

Each start draws a new epoch and stores `node.start` first. When the socket
listens, one readiness line goes to stdout (with `--json`: `node`, `epoch`,
`socket`, `public_key`). Diagnostics go to stderr. Exit 2 when the node cannot
start: no node name, another node on the same state, a live socket, or a key
file open to other users.

    culture-chat server run [--node thor] [--socket PATH] [--state-dir DIR] [--json]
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
    config = Config(
        node=node,
        socket=Path(args.socket) if args.socket else socket_path(),
        state=Path(args.state_dir) if args.state_dir else state_dir(),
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
