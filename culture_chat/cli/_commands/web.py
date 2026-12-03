"""``culture-chat web`` — serve the chat's page program on a Unix socket until SIGTERM."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.paths import socket_path, state_dir

COMMANDS = [
    (("web",), "serve the web program on a Unix socket until SIGTERM (sign-in off unless set)"),
]

EXPLAIN = {
    ("web",): """\
# culture-chat web

Runs the web program in the foreground until SIGTERM or SIGINT, then exits 0.
It is a client of the node's socket and imports nothing of the node; it holds
one node session per signed-in person (`docs/web.md`).

- listens on `--listen-unix PATH` (default `<state>/web.sock`) only: a Unix
  socket of mode 0600 in a directory of mode 0700 owned by its user (a missing
  one is made; a wider one stops the start, exit 2). There is no TCP listener
  and no option that makes one; the operator's proxy forwards to the socket.
  `--proxy-group GROUP` is for a proxy that runs as another user and may not
  override file modes: the directory must exist, be yours, of that group,
  mode 2750 or 0750, with no access control list (exit 2 otherwise; it is
  never made), and the socket is 0660 of that group. Every process in that
  group can then sign in as any approved person.
- configuration: `--config PATH` (default `<state>/web.json`), JSON with no
  secret: `public_name` (the name the page is reached by, for example
  `chat.example.com`), `proof` (`private_network`, or absent: sign-in off),
  `stream_buffer` (bytes, optional), `forwarded_host` (true when the proxy
  replaces `X-Forwarded-Host` with the browser's Host, as `tailscale serve`
  with a `unix:` target does; the page's name is then read from that header
  and never from `Host`; false by default). A missing file means sign-in off: only
  `/health` answers, every personal route is refused.
- with the proof on: the web-marked account `CULTURE_CHAT_AGENT` and its secret
  `CULTURE_CHAT_CREDENTIAL` (in a service, from `<state>/web.env`, mode 0600),
  the node socket (`--socket`, else `$CULTURE_CHAT_SOCKET` or the XDG path),
  and `CULTURE_CHAT_PG_DSN` (also from `web.env`: a login role of
  `<database>_web`, named after the chat's database, which keeps its sessions
  and reads vectors, and may not read people or grants; a role with more
  rights is refused at start, exit 2; `docs/database.md`). A database that
  does not answer yet, or that the node has not migrated to this release yet,
  is tried again every second for 30 seconds (`CULTURE_CHAT_DATABASE_WAIT`,
  seconds; 0 fails at once) before the program gives up with exit 2.

Sign-in: the proxy's `Tailscale-User-Login` header names the person, believed
only because it arrived on this socket; the node decides at `hello.person`
whether the person is approved. A session cookie (HttpOnly, Secure,
SameSite=Lax) holds a random id; Postgres holds only its hash; refused after 7
days idle or 30 in all. A change or an event stream needs the page's own Origin
and Host. Only the private network proof is built (the password proof is
planned).

Pages: `/` (the rooms the person holds a grant for), `/room`, `/thread`,
`/threads`, `/runs`, `/drawing` (a room's messages drawn from their vectors by
the cited embeddings-tumbler script; `GET /api/vectors` gives ids and numbers
only, for the messages the node returned to the person), rendered on the
server with every chat text escaped, plain forms (`/sign-in`, `/post`,
`/join`) that work without script, and the page's script and stylesheet
from the package under `/static/<version>/`. One event stream per page
(`POST /api/events`). A run is a card whose one control is a reply in the
run's thread.

When the socket listens, one readiness line goes to stdout (with `--json`:
`listen`, `public_name`, `proof`). Exit 1 for an invalid configuration, 2 when
the program cannot start (a wide directory, a live socket, no database).

    culture-chat web [--listen-unix PATH] [--proxy-group GROUP] [--config PATH] \\
        [--socket PATH] [--json]
""",
}


#: How long the program waits at start for a database that is not ready yet.
DATABASE_WAIT = 30.0
DATABASE_WAIT_ENV = "CULTURE_CHAT_DATABASE_WAIT"


def _database_wait() -> float:
    raw = os.environ.get(DATABASE_WAIT_ENV, "").strip()
    try:
        return max(0.0, float(raw)) if raw else DATABASE_WAIT
    except ValueError:
        raise CliError(
            EXIT_USER_ERROR, f"{DATABASE_WAIT_ENV} is not a number of seconds", "unset it"
        ) from None


def cmd_web(args: argparse.Namespace) -> int:
    from culture_chat.db import DSN_ENV
    from culture_chat.web.config import ConfigError, load
    from culture_chat.web.listen import ListenError, group_id
    from culture_chat.web.main import Settings, StartError, run

    state = state_dir()
    try:
        config = load(Path(args.config) if args.config else state / "web.json")
    except ConfigError as err:
        raise CliError(EXIT_USER_ERROR, str(err), "see: culture-chat explain web") from None
    try:
        proxy_gid = None if args.proxy_group is None else group_id(args.proxy_group)
    except ListenError as err:
        raise CliError(EXIT_USER_ERROR, str(err), "name a group of this machine") from None
    settings = Settings(
        listen=Path(args.listen_unix).absolute() if args.listen_unix else state / "web.sock",
        config=config,
        node_socket=Path(args.socket) if args.socket else socket_path(),
        account=os.environ.get("CULTURE_CHAT_AGENT", ""),
        credential=os.environ.get("CULTURE_CHAT_CREDENTIAL", ""),
        dsn=os.environ.get(DSN_ENV, "").strip() or None,
        state=state,
        proxy_gid=proxy_gid,
        database_wait=_database_wait(),
    )

    def ready(info: dict) -> None:
        if args.json:
            emit_result(dict(info, listening=True), json_mode=True)
        else:
            emit_result(f"web listening on {info['listen']}", json_mode=False)
        sys.stdout.flush()
        proof = info["proof"] or "off"
        emit_diagnostic(f"culture-chat web: sign-in {proof}; SIGTERM stops")

    try:
        run(settings, ready)
    except StartError as err:
        raise CliError(EXIT_ENV_ERROR, str(err), "see: culture-chat explain web") from None
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("web", help="Serve the web program on a Unix socket until SIGTERM.")
    p.add_argument("--listen-unix", help="Unix socket to listen on (default: <state>/web.sock).")
    p.add_argument(
        "--proxy-group",
        help="Group whose members may reach the socket too (0660); you make its directory first.",
    )
    p.add_argument("--config", help="Configuration file (default: <state>/web.json).")
    p.add_argument("--socket", help="Node socket (default: $CULTURE_CHAT_SOCKET or XDG path).")
    p.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p.set_defaults(func=cmd_web)
