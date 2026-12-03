"""The ``explain`` bodies and the one-line summaries of ``culture-chat service``."""

from __future__ import annotations

COMMANDS = [
    (("service", "install"), "write the server and bridge units; web, embed, compact on request"),
    (("service", "uninstall"), "remove the units and their state files; the rest stays"),
    (("service", "start"), "start the server, then the bridge"),
    (("service", "stop"), "stop the bridge, then the server"),
    (("service", "upgrade"), "install a newer build, rewrite changed units, switch to it"),
    (("service", "rollback"), "return to the previous build"),
    (("service", "status"), "show the builds and the units' states (read-only)"),
]

_COMMON = """\
Dry run by default: the verb prints each step and changes nothing. `--apply`
does the steps. Options: `--node` (default `server.name` in `server.yaml`),
`--unit-dir` (default `~/.config/systemd/user`), `--root` (default
`~/.local/share/culture-chat`), `--state-dir`, `--socket`, `--allow-dev-root`.
"""

EXPLAIN = {
    ("service",): f"""\
# culture-chat service

Runs this machine's node and its run bridge as two systemd **user** units (and, when
asked, `web`, `embed` and `compact` as three more),
`culture-chat-server-<node>.service` and `culture-chat-bridge-<node>.service`.
Both restart on failure (`Restart=on-failure`, `RestartSec=5`) and start at boot
once `loginctl enable-linger "$USER"` was run. The bridge starts after the
server and does not stop with it. Each build is its own virtual environment
under `<root>/releases/<label>/venv`; `<root>/current` and `<root>/previous` are
symlinks, so an upgrade or a roll-back is one symlink swap and never touches the
state directory (rooms and messages).

{_COMMON}
## Verbs

- `service install [--wheel W]`, `service uninstall`
- `service start`, `service stop`
- `service upgrade --wheel W`, `service rollback [--to LABEL]`
- `service status`
- `service overview`

Full sequence and what is not verified: `docs/service.md`.
""",
    ("service", "overview"): """\
# culture-chat service overview

Lists the `service` verbs. Read-only.

    culture-chat service overview [--json]
""",
    ("service", "install"): f"""\
# culture-chat service install

Writes both units, runs `systemctl --user daemon-reload` and `enable` (it does
not start them). With `--wheel W` it also builds release `<version>` from the
wheel and points `current` at it. Running it again rewrites the same content; a
unit file whose content differs is named in a `replace ... (its content
differs)` step, in the dry run and with `--apply`.

`--bridge-agent ID` (required unless `--without-bridge`) is the bridge's own
agent account on this node, written into the bridge unit as `bridge run --as ID`.
The unit requires `<state>/bridge.env`, one line `CULTURE_CHAT_CREDENTIAL=<the
account's secret>`, mode 0600; `install` warns (and still installs) when it is
missing or not 0600. `--without-bridge` installs the server unit only.
`--listen <ip>:<port>` puts the node's link listen address on the server unit.
Without it, an install over an installed server unit keeps that unit's address
(uninstall first to remove it).

Off unless asked: `--with-web`, `--with-embed`, `--with-compact` also write that
program's unit (`culture-chat-<name>-<node>.service`). `--database` makes the
server unit name `<state>/db.env` too. Secrets come only from `EnvironmentFile=`
files of mode 0600 under the state directory: `db.env` (the node's database
address and password; the server with `--database`), `gateway.env` (the
gateway key; embed, compact), `web.env` (the web account, its secret and its
database address as a `<database>_web` login role), `embed.env` (the same
for the embed program, a `<database>_embed` login role) and `compact.env` (the
compact program's account and its secret; no database).
`install` exits 1 on one wider than 0600, warns about a missing one, and never
reads or prints a file's content. The web unit listens on a Unix socket
(`--web-socket`, default `<state>/web.sock`), never a port. `--web-proxy-group
GROUP` is for a proxy that runs as another user and may not override file
modes (a confined daemon): the socket's directory must then exist, be yours,
of that group, mode 2750 and without an access control list, and the socket
is made 0660 of that group; it needs `--with-web`.

{_COMMON}
    culture-chat service install --bridge-agent ID [--without-bridge] [--listen IP:PORT] \\
        [--database] [--with-web] [--with-embed] [--with-compact] [--web-socket PATH] \\
        [--web-proxy-group GROUP] \\
        [--wheel PATH] [--label NAME] [--installer-arg ARG] [--apply]
""",
    ("service", "uninstall"): f"""\
# culture-chat service uninstall

Stops (bridge, then server), disables and removes the units whose files exist, and removes
the state files of the programs whose units it removed (`registry-status.json` with the server
unit, `embed-status.json`, `compact-status.json`), so `status` and `doctor` do not report a
removed program as stopped. The rest of the state directory and the releases are kept. With no
units installed it does nothing and exits 0.

{_COMMON}
    culture-chat service uninstall [--apply]
""",
    ("service", "start"): f"""\
# culture-chat service start

`systemctl --user start` for the server, then the bridge (the units installed),
then, after `--settle` seconds (default 3), `systemctl --user is-active` for each,
then (with the server unit) one plain connect to the node's socket, no hello: a unit
that is not active, or a socket that does not accept the connection, is exit 2. That
proves the units were active and the node's socket accepted a connection at that
time; not that the bridge has connected or signed in (it waits up to 30 seconds for
its node, and its unit reads active meanwhile), nor anything after it.

{_COMMON}
    culture-chat service start [--settle SECONDS] [--apply]
""",
    ("service", "stop"): f"""\
# culture-chat service stop

`systemctl --user stop` for the bridge, then the server (the units installed).

{_COMMON}
    culture-chat service stop [--apply]
""",
    ("service", "upgrade"): f"""\
# culture-chat service upgrade

Builds the new release and checks it starts (`culture-chat --version`) while the
old one still runs. Then: stop the bridge and the server, point `current` at the
new release and `previous` at the old one, start the server and the bridge, and
after `--settle` seconds (default 3) check each is active and that the node's
socket accepts a connection. When a start or that check fails, `current` goes
back to the old release, the units are started again and the exit is 2. The
label defaults to the wheel's version; an existing label is reused, never
rebuilt.

Each installed unit is compared with what this culture-chat renders for the same
options (read back from the unit): one that differs is a `rewrite <path>` step naming
the lines that go and come, then `daemon-reload`, before the flip; `--apply` records
the old text under `<root>/releases/<old>/units/` first, and a failed start puts it
back. A unit to rewrite that names a missing env file stops the verb before anything
changes (exit 1), naming the file and its variables (names only). Run it with the new
build's command; see `docs/service.md`, "Upgrading from 0.13.0".

{_COMMON}
    culture-chat service upgrade --wheel PATH [--label NAME] [--installer-arg ARG] \\
        [--settle SECONDS] [--apply]
""",
    ("service", "rollback"): f"""\
# culture-chat service rollback

Returns to `previous` (or `--to LABEL`): stop, swap `current` and `previous`,
start and check `is-active` and the node's socket after `--settle` seconds (a
failure puts `current` back), restoring the unit texts recorded when the upgrade from
that release rewrote them (with `daemon-reload`). The newer release stays on disk.
A node refuses a store written by a different schema version, so roll back only
across builds that share one.

{_COMMON}
    culture-chat service rollback [--to LABEL] [--settle SECONDS] [--apply]
""",
    ("service", "status"): """\
# culture-chat service status

Read-only: the current and previous release, the releases on disk and each
unit's `systemctl --user is-active` answer, and the part two state under `part_two` with
`--json`: whether Postgres answers (as the node last said, with the age of its copy of people
and grants, which keeps growing while the node or Postgres is down), whether the embed and
compact programs run, how many messages wait to be embedded, whether the gateway said hold, and
the last compaction of each room. All of it is read from small state files in the state
directory (`registry-status.json`, `embed-status.json`, `compact-status.json`) and from the
node's store, read only: nothing connects to Postgres or the gateway, so it answers at once. A
program that is not running is reported as not running with when it was last seen, never as its
old values current, and as "stopped on purpose" when it stopped cleanly and its unit is not
installed or is inactive. See `docs/service.md`.

    culture-chat service status [--json]
""",
}
