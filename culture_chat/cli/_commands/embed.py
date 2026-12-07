"""``culture-chat embed`` — embed the messages of the rooms the operator names, until SIGTERM."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.paths import socket_path, state_dir

KEY_ENV = "CULTURE_CHAT_GATEWAY_KEY"
#: Where each secret comes from in a service (``docs/service.md``).
OWN_ENV, GATEWAY_FILE = "embed.env", "gateway.env"
_SEE = "see: culture-chat explain embed"

COMMANDS = [
    (("embed",), "embed the named rooms' messages through the model gateway until SIGTERM"),
]

EXPLAIN = {
    ("embed",): """\
# culture-chat embed

Runs the embed program in the foreground until SIGTERM or SIGINT, then exits 0
(design record Decision 10; `docs/embed.md`). It is a client of the node's
socket, signed in with an account that carries the `embed` mark
(`culture-chat accounts embed <id> --rooms ...`): the node sends it the events of
the rooms the mark names, and refuses everything it would send. Each new message
of those rooms is embedded by the model gateway's lane that `model` names
(default `gemma2-embed`) at 256 dimensions, one request at a time, and its
vector written to Postgres under that model's name (the `vectors` table, one
vector per message id). Before each request it reads the
gateway's status: while the gateway says hold, or its status cannot be read, it
sends nothing and looks again after `interval_s`. A message's text goes to the
gateway only, never into a log line.

- configuration: `--config PATH` (default `<state>/embed.json`), JSON with no
  secret: `gateway` (`http://<loopback ip>:<port>`; another host, or a name, is
  refused before any request), `interval_s` (optional, 1 to 3600, default 5),
  `model` (optional, default `gemma2-embed`: the gateway's name for the
  embedding model, 1 to 200 characters of printable ASCII without spaces) and
  `prompt_name` (optional, default `document`, at most 64 such characters;
  `null` sends no `prompt_name`). The web program draws only the vectors of the
  model named in `<state>/embed.json`. A message that already has a vector is
  not embedded again when `model` changes (`docs/embed.md`).
- environment (in a service, `<state>/embed.env` and `<state>/gateway.env`, mode
  0600): `CULTURE_CHAT_AGENT` and `CULTURE_CHAT_CREDENTIAL` (the embed-marked
  account), `CULTURE_CHAT_PG_DSN` (a login role of `<database>_embed`, named after the
  chat's database, which may only write vectors; a role with more rights is
  refused at start, exit 2), `CULTURE_CHAT_GATEWAY_KEY` (the gateway's key).
- the node socket: `--socket`, else `$CULTURE_CHAT_SOCKET` or the XDG path.

Once the database answers with a schema it knows, as a role that is no more than
a login of `<database>_embed`, one readiness line goes to stdout (with `--json`:
`embedding`, `gateway`, `model`). Exit 1 for an invalid configuration or a key that is not
printable ASCII without spaces (at most 512 characters; the key is never shown),
2 when it cannot start (no account, key or database, or a database role with more
rights). A message the gateway or the database refuses is tried at most 5 times,
then set aside (`docs/embed.md`). It stops within about a second of SIGTERM, a
request in flight included. Messages are delivered whether it runs or not.

    culture-chat embed [--config PATH] [--socket PATH] [--json]
""",
}


def required(name: str, where: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise CliError(EXIT_ENV_ERROR, f"{name} is not set ({where})", _SEE)
    return value


def cmd_embed(args: argparse.Namespace) -> int:
    from culture_chat.db import DSN_ENV, DatabaseError
    from culture_chat.embed.config import ConfigError, load
    from culture_chat.embed.gateway import KEY_RULE, key_ok
    from culture_chat.embed.main import Settings, run
    from culture_chat.embed.vectors import Vectors

    try:
        config = load(Path(args.config) if args.config else state_dir() / "embed.json")
    except ConfigError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _SEE) from None
    settings = Settings(
        node_socket=Path(args.socket) if args.socket else socket_path(),
        account=required("CULTURE_CHAT_AGENT", OWN_ENV),
        credential=required("CULTURE_CHAT_CREDENTIAL", OWN_ENV),
        key=required(KEY_ENV, GATEWAY_FILE),
        dsn=required(DSN_ENV, OWN_ENV),
        gateway=config.gateway,
        interval_s=config.interval_s,
        state=state_dir(),
        model=config.model,
        prompt_name=config.prompt_name,
    )
    if not key_ok(settings.key):  # checked before any header is built; never quoted
        raise CliError(
            EXIT_USER_ERROR, f"{KEY_ENV} is not usable: it must be {KEY_RULE} (not shown)", _SEE
        )
    vectors = Vectors(settings.dsn)
    try:
        vectors.known(["-"])  # the database answers, as this role, with a schema it knows
    except DatabaseError as err:
        raise CliError(EXIT_ENV_ERROR, str(err), _SEE) from None
    finally:
        vectors.close()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    host, port = config.gateway
    where = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    if args.json:
        emit_result({"embedding": True, "gateway": where, "model": config.model}, json_mode=True)
    else:
        text = f"embedding with {config.model} through the gateway at {where}"
        emit_result(text, json_mode=False)
    sys.stdout.flush()
    run(settings, lambda line: emit_diagnostic(f"culture-chat embed: {line}"), stop)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("embed", help="Embed the named rooms' messages until SIGTERM.")
    p.add_argument("--config", help="Configuration file (default: <state>/embed.json).")
    p.add_argument("--socket", help="Node socket (default: $CULTURE_CHAT_SOCKET or XDG path).")
    p.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p.set_defaults(func=cmd_embed)
