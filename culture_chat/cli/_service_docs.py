"""The ``explain`` bodies and the one-line summaries of ``culture-chat service``."""

from __future__ import annotations

COMMANDS = [
    (("service", "install"), "write the server and bridge user units (and a build with --wheel)"),
    (("service", "uninstall"), "remove both units; state and releases stay"),
    (("service", "start"), "start the server, then the bridge"),
    (("service", "stop"), "stop the bridge, then the server"),
    (("service", "upgrade"), "install a newer build and switch to it"),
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

Runs this machine's node and its run bridge as two systemd **user** units,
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
wheel and points `current` at it. Running it again rewrites the same content.

{_COMMON}
    culture-chat service install --wheel PATH [--label NAME] [--installer-arg ARG] [--apply]
""",
    ("service", "uninstall"): f"""\
# culture-chat service uninstall

Stops (bridge, then server), disables and removes both units. The state
directory and the releases are kept. With no units installed it does nothing
and exits 0.

{_COMMON}
    culture-chat service uninstall [--apply]
""",
    ("service", "start"): f"""\
# culture-chat service start

`systemctl --user start` for the server, then the bridge.

{_COMMON}
    culture-chat service start [--apply]
""",
    ("service", "stop"): f"""\
# culture-chat service stop

`systemctl --user stop` for the bridge, then the server.

{_COMMON}
    culture-chat service stop [--apply]
""",
    ("service", "upgrade"): f"""\
# culture-chat service upgrade

Builds the new release and checks it starts (`culture-chat --version`) while the
old one still runs. Then: stop the bridge and the server, point `current` at the
new release and `previous` at the old one, start the server and the bridge. When
a start fails, `current` goes back to the old release, the units are started
again and the exit is 2. The label defaults to the wheel's version; an existing
label is reused, never rebuilt.

{_COMMON}
    culture-chat service upgrade --wheel PATH [--label NAME] [--installer-arg ARG] [--apply]
""",
    ("service", "rollback"): f"""\
# culture-chat service rollback

Returns to `previous` (or `--to LABEL`): stop, swap `current` and `previous`,
start. The newer release stays on disk. A node refuses a store written by a
different schema version, so roll back only across builds that share one.

{_COMMON}
    culture-chat service rollback [--to LABEL] [--apply]
""",
    ("service", "status"): """\
# culture-chat service status

Read-only: the current and previous release, the releases on disk and each
unit's `systemctl --user is-active` answer.

    culture-chat service status [--json]
""",
}
