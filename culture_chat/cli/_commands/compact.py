"""``culture-chat compact`` — compact the rooms the operator names, until SIGTERM."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from culture_chat.cli._commands.embed import GATEWAY_FILE, KEY_ENV, required
from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.paths import socket_path, state_dir

#: The compact program's own secret file in a service (``docs/service.md``).
OWN_ENV = "compact.env"
_SEE = "see: culture-chat explain compact"

COMMANDS = [
    (("compact",), "compact the named rooms through the model gateway until SIGTERM"),
]

EXPLAIN = {
    ("compact",): """\
# culture-chat compact

Runs the compact program in the foreground until SIGTERM or SIGINT, then exits 0
(design record Decision 11; `docs/compact.md`). It is a client of the node's
socket, signed in with an account that carries the `compactor` mark
(`culture-chat accounts compactor <id> --rooms ...`): it reads, joins and compacts
only the rooms the mark names, and only those homed on this node. A compaction is
one more event, `room.compaction`, naming the first and last message of the
stretch it covers, the model and the compressed text: no message is removed or
changed, and a replay still returns every one.

It compacts a room when the room's messages after its last compaction pass the
room's budget, and when the operator asks (`culture-chat rooms compact <room>`, or
"Compact now" on the page for a person `web.json` names as an operator). It asks
the gateway's chat model one request at a time; before each it reads the gateway's
status, and while the gateway says hold, or its status cannot be read, it sends
nothing and the asks wait. No message text or compressed text goes into a log line.

- configuration: `--config PATH` (default `<state>/compact.json`), JSON with no
  secret: `gateway` (`http://<loopback ip>:<port>`), `model` (the gateway's chat
  model; required), `interval_s` (1 to 3600, default 5), `keep` (the newest
  messages left out of a stretch, default 10), `budget` and `rooms` (each room's
  budget: `messages`, `chars`; default 400 and 120,000), `request` (the most one
  compaction compresses; default 200 messages, 60,000 characters).
- environment (in a service, `<state>/compact.env` and `<state>/gateway.env`, mode
  0600): `CULTURE_CHAT_AGENT` and `CULTURE_CHAT_CREDENTIAL` (the compactor-marked
  account), `CULTURE_CHAT_GATEWAY_KEY` (the gateway's key).
- the node socket: `--socket`, else `$CULTURE_CHAT_SOCKET` or the XDG path.

One readiness line goes to stdout (with `--json`: `compacting`, `gateway`,
`model`). Exit 1 for an invalid configuration, 2 when the account or the key is
missing. Messages are delivered whether it runs or not.

    culture-chat compact [--config PATH] [--socket PATH] [--json]
""",
}


def cmd_compact(args: argparse.Namespace) -> int:
    from culture_chat.compact import asks
    from culture_chat.compact.config import ConfigError, load
    from culture_chat.compact.main import Settings, run

    state = state_dir()
    try:
        config = load(Path(args.config) if args.config else state / "compact.json")
    except ConfigError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _SEE) from None
    settings = Settings(
        node_socket=Path(args.socket) if args.socket else socket_path(),
        account=required("CULTURE_CHAT_AGENT", OWN_ENV),
        credential=required("CULTURE_CHAT_CREDENTIAL", OWN_ENV),
        key=required(KEY_ENV, GATEWAY_FILE),
        asks_dir=asks.directory(state),
        gateway=config.gateway,
        model=config.model,
        interval_s=config.interval_s,
        keep=config.keep,
        budgets=config.budgets,
        request=config.request,
        state=state,
    )
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    host, port = config.gateway
    where = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    if args.json:
        ready = {"compacting": True, "gateway": where, "model": config.model}
        emit_result(ready, json_mode=True)
    else:
        emit_result(f"compacting through the gateway at {where} ({config.model})", json_mode=False)
    sys.stdout.flush()
    run(settings, lambda line: emit_diagnostic(f"culture-chat compact: {line}"), stop)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("compact", help="Compact the named rooms until SIGTERM.")
    p.add_argument("--config", help="Configuration file (default: <state>/compact.json).")
    p.add_argument("--socket", help="Node socket (default: $CULTURE_CHAT_SOCKET or XDG path).")
    p.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p.set_defaults(func=cmd_compact)
