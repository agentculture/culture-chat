# Running a node as services

`culture-chat service` installs the node and its run bridge as two systemd
**user** units, starts and stops them, upgrades to a newer build and returns to
the older one. The pattern follows culture's `docs/durable-mesh.md`: one unit per
long-running piece, `Restart=on-failure` with `RestartSec=5`,
`WantedBy=default.target`, the dependent unit ordered after the server with
`After=` and `Wants=` (never `Requires=`), and `loginctl enable-linger` so the
units start at boot.

**Dry run by default.** Every verb that would change the machine prints its
steps and changes nothing unless you add `--apply`. (culture-agents' verbs take
`--dry-run` to opt in to a preview; here the preview is the default and `--apply`
is the opt-in.) `service status` only reads.

## The units

| Unit | Runs | Notes |
|------|------|-------|
| `culture-chat-server-<node>.service` | `<root>/current/bin/culture-chat server run --node <node> --socket S --state-dir D [--listen ADDR]` | restarts on failure; `--listen` only when `install --listen ADDR` was given |
| `culture-chat-bridge-<node>.service` | `<root>/current/bin/culture-chat bridge run --as <bridge agent>` | `After=` and `Wants=` the server; `Environment=` for the socket and state; `EnvironmentFile=<state>/bridge.env` (required, see below); left out with `install --without-bridge` |

### The bridge's account and `bridge.env`

`service install` needs `--bridge-agent <node>-<name>`, the bridge's own agent
account on this node (or `--without-bridge` to install the server unit only).
It is written into the unit as `bridge run --as <id>`. Create and mark the
account first, on the node's host:

```bash
culture-chat accounts add thor-bridge        # prints the secret once
culture-chat accounts bridge thor-bridge --on
```

`<state>/bridge.env` must hold exactly one line, the secret that `accounts add`
printed:

```text
CULTURE_CHAT_CREDENTIAL=<secret>
```

Give it mode 0600, owned by the user that runs the units
(`chmod 600 <state>/bridge.env`). The unit names it without `-`, so systemd does
not start the bridge while the file is missing, rather than restarting a bridge
without a secret every five seconds. `install` warns (and still installs) when
the file is missing or its mode is not 0600.

### Optional programs: web, embed, compact (off by default)

Three more programs have units, and none is installed unless `service install`
is given its flag. A plain `install` writes the two units above and nothing else;
`start`, `stop`, `uninstall` and `status` act on the units whose files exist.
The programs themselves (`culture-chat web`, `embed`, `compact`) are built by
other tasks of D3 part two; this section covers only their units, which
`tests/test_service_optional_units.py` checks against the rendered text.

| Unit | Flag | Runs | Secret files it names |
|------|------|------|-----------------------|
| `culture-chat-web-<node>.service` | `--with-web` | `culture-chat web --listen-unix <web socket>` | `<state>/db.env` |
| `culture-chat-embed-<node>.service` | `--with-embed` | `culture-chat embed` | `<state>/db.env`, `<state>/gateway.env` |
| `culture-chat-compact-<node>.service` | `--with-compact` | `culture-chat compact` | `<state>/gateway.env` |

Each follows the server (`After=` and `Wants=`, never `Requires=`) and carries
`Environment=` for the node socket and the state directory. The web unit listens
on a Unix socket (`--web-socket`, default `<state>/web.sock`), never a TCP port;
how a person reaches it is the operator's proxy. The node's own unit names
`<state>/db.env` only with `install --database`, so an install without a database
is unchanged. Start order is server, bridge, web, embed, compact; stop is the
reverse.

**Secrets.** `db.env` holds the database address and password, `gateway.env`
the model gateway's key, as `NAME=value` lines. A unit never holds either: not
in the file, not on a command line. `install` checks only the mode of each file
its units name: wider than 0600 is exit 1 with the path and the mode, before
anything is written; missing is a warning (the unit will not start until the
file exists); a link or a directory is refused. It never reads a file's content
and no message quotes it.

**Failure text.** `culture_chat/service/redact.py` turns a connection failure
into `ClassName: text` with every URL, `user:secret@host` pair and
`password=...`-style value replaced, and any secret the caller knows removed
wherever it appears. `service` prints every apply failure through it. The
database package is built in another worktree; calling the helper from the
database connection code, its log lines and `doctor` is left to the merge
(NOT VERIFIED until then).

Both units name `<root>/current/bin/culture-chat`. `current` is a symlink onto a
release, so an upgrade changes what the units run without rewriting them. The
default root is `$HOME/.local/share/culture-chat`; a root inside a `.venv` or a
`.worktrees*` directory is refused (the 2026-07-03 outage in `durable-mesh.md`),
unless `--allow-dev-root` is given.

## One documented sequence

Build two wheels (`uv build --wheel`), then on the node:

```bash
# install the server and the bridge, with the older build; then start at boot
culture-chat service install --node thor --bridge-agent thor-bridge \
  --wheel dist/culture_chat-0.11.1-py3-none-any.whl --apply
loginctl enable-linger "$USER"
culture-chat service start --node thor --apply

# upgrade to a newer build (the older one stays on disk)
culture-chat service upgrade --node thor --wheel dist/culture_chat-0.11.2-py3-none-any.whl --apply

# return to the older build
culture-chat service rollback --node thor --apply

# remove the units (state and releases stay)
culture-chat service stop --node thor --apply
culture-chat service uninstall --node thor --apply
```

Leave out `--apply` on any line to see the steps first. When `install` would
overwrite a unit file whose content differs, its step says `replace <path> (its
content differs)`, in the dry run and with `--apply`. `start`, `stop` and
`uninstall` act only on the unit files that exist. Upgrade builds the new
release and runs its `--version` while the old build still serves; then it stops
the bridge and the server, flips `current` (and `previous`), starts the server and
the bridge. If a start fails, `current` goes back, the units start again and the
exit is 2.

With `Type=simple`, `systemctl start` returns as soon as the process is forked,
before it has proved anything. So `start`, `upgrade` and `rollback` then wait
`--settle` seconds (default 3), ask `systemctl --user is-active` for each unit,
and, when the server unit is installed, connect once to the node's socket (the
`--socket` the units use; a plain connect bounded by 5 seconds, no hello, closed at
once). A unit that is not active, or a socket that does not accept the connection
(`the node's socket <path> does not accept a connection <settle>s after start
(<reason>)`), fails the step and, for `upgrade` and `rollback`, puts `current` back
and starts the units again; the exit is 2. The dry run lists the socket check as
its own step. What the check proves: each unit was `active` and the node's socket
accepted a connection, at the settle time. What it does not prove: that the bridge
has connected to its node or signed in, that anything was served, or anything after
the settle time. A process that fails after it is not caught (its unit's
`Restart=` takes over).

The server unit counts as started before the node's socket exists, so `bridge run`
waits for the socket at start (up to 30 seconds, retrying about every 0.25 seconds;
see `docs/bridge.md`) and its unit stays `active` meanwhile. Before the bridge
waited, it exited 2 at once on the missing socket and systemd restarted it only
after `RestartSec=5`, so a check made after 3 seconds read `activating` and failed
the step. With the waiting bridge alone, a new node that stayed alive without a
listening socket would have passed `is-active`; the socket check catches it.

The units themselves were loaded, enabled and started by real systemd 255 on 3
real machines (seen; culture-agents `docs/d3/part-one-acceptance.md`). `service
upgrade` and the rollback after a failed start were then seen on one real machine
with systemd 255: the first upgrade failed because the bridge unit read
`activating` 3 seconds after the start (the bridge had exited at once, the node's
socket not yet there, and systemd restarted it after `RestartSec`) and rolled
back cleanly; a second upgrade with `--settle 10` succeeded, with one bridge
restart. The wait in `bridge run` is the fix for that: the bridge's wait for its
node was seen once on one real machine at the first build of this change; of the fixes made since, the socket check was seen passing once on that machine (`service start` and an upgrade to the fixed build); its failing case, a stop during the wait and the retry rules are NOT VERIFIED on a real machine. `service install` and `service rollback` as verbs were not run on
a real machine (NOT VERIFIED). Rooms and messages live in the state directory
(`node.db`, `node.key`, `accounts.json`), which no verb here touches.

A node refuses a store written by a different schema version
(`store schema version N is not M`), so roll back only across builds that share
one. Both builds above use schema 1.

## What is verified

| Row | Status | Where |
|-----|--------|-------|
| install, upgrade and roll back with two locally built wheels in temporary virtual environments; stored rooms and messages readable after each step | verified | `tests/test_service_upgrade.py` |
| the units carry `Restart=on-failure` and `RestartSec=5`; a node killed with SIGKILL and restarted from the unit's own `ExecStart` has its messages | verified by an emulated supervisor (a test reads the unit's lines and restarts the child), not by systemd | `tests/test_service_upgrade.py`, `tests/test_service_units.py` |
| dry run changes nothing; `--apply` writes the units and calls `systemctl --user` in the documented order | verified against a recording fake `systemctl` | `tests/test_service_units.py` |
| the units written by `install --apply` are loaded, enabled and started by a real user manager (systemd 255, on 3 real machines) | seen | culture-agents `docs/d3/part-one-acceptance.md` ("Also seen"); `systemd-analyze verify` is not in the record |
| restart after a crash under real systemd | seen | a node killed with SIGKILL was restarted by systemd on a real machine (a new process 5.4 s after the kill in one case), 3 kills on 2 machines; same record |
| restart after a reboot (`enable` plus `enable-linger`) | NOT VERIFIED | no machine was rebooted |
| `service upgrade`, and the rollback after a failed start, under real systemd 255 | seen on one real machine | the first upgrade failed (the bridge unit was `activating` after 3 s) and rolled back cleanly; the second, with `--settle 10`, succeeded with one bridge restart; the run was of 0.12.0 to 0.12.2, before the bridge waited for its node |
| `service upgrade` with the bridge waiting for its node, under real systemd 255 | seen on one real machine, once | an upgrade from 0.12.2 to the first build of this change (before the stop during the wait, the socket check and the retry rules) with the default 3 s check succeeded: the bridge logged that it was waiting for the node, was ready 0.3 s later, and its unit was not restarted |
| `service rollback` as a verb, and `service install --apply` followed by the check, on a real machine since the bridge waits for its node | NOT VERIFIED | not run |
| `bridge run` started before its node's socket exists comes up once the node appears; with no node it exits 2 after the wait; a refused identity fails at once; SIGTERM during the wait exits 0 without a ready line; `--node-wait` outside 0 to 600 is exit 1 | verified with real node and bridge processes | `tests/test_bridge_wait.py` |
| the wait retries only no socket file, a stale socket and a connection closed before the hello is answered; every other dial error, a refusal and a hello timeout fail at once; only the first sign-in waits | verified with fake listeners and an injected clock, in process | `tests/test_client_wait.py`, `tests/test_bridge_sessions.py` |
| the socket check after a start, under real systemd 255 | seen passing on one real machine, once | `service start --apply` with the fixed build: both units active, then the connect to the node's socket succeeded; the failing case was not staged |
| a stop during the wait, the socket check's failing case and the retry rules on a real machine | NOT VERIFIED | not staged: starting the bridge unit also starts its node, so the bridge waits for a fraction of a second only |
| the optional units are off unless asked; no unit holds a password or key; an env file wider than 0600 is refused; the web unit names a Unix socket; start and stop order covers them | verified against the rendered units and the CLI with a recording fake `systemctl`; the programs do not exist yet, so a real start is NOT VERIFIED | `tests/test_service_optional_units.py` |
| a failed connection is described without a password or connection string | verified for the helper only; wiring into the database code is NOT VERIFIED | `tests/test_service_optional_units.py` |
| the units carry `--as <bridge agent>`, `--listen` when given, and a required `EnvironmentFile`; `install` warns about a missing or open `bridge.env` | verified against the rendered units and the CLI | `tests/test_service_units.py` |
| `start`, `upgrade` and `rollback` check `is-active` after `--settle` seconds, then that the node's socket accepts a connection; a failed check puts `current` back | verified against a recording fake `systemctl` and a test socket that accepts (or none) | `tests/test_service_units.py`, `tests/test_service_upgrade.py` |
| `culture-chat bridge run` as the unit's command, under real systemd | seen | the bridge unit ran `bridge run` as its command on one real machine, and read `activating` while its node was down; same record |
| the `is-active` check under real systemd | seen | it ran in the upgrade above and read `activating` for the bridge unit; it proves the process is alive, not that the bridge connected |
| install on a node without `uv` (falls back to `python -m venv` and `pip`) | NOT VERIFIED | not exercised here |

Acceptance on real machines: run the sequence above, then
`systemctl --user kill -s KILL culture-chat-server-thor.service` and check
`culture-chat service status` after the restart (the kill and restart were done
on real machines); reboot and check again (NOT VERIFIED).
