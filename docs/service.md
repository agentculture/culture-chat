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
| `culture-chat-server-<node>.service` | `<root>/current/bin/culture-chat server run --node <node> --socket S --state-dir D` | restarts on failure |
| `culture-chat-bridge-<node>.service` | `<root>/current/bin/culture-chat bridge run` | `After=` and `Wants=` the server; `Environment=` for the socket and state; `EnvironmentFile=-<state>/bridge.env` (optional, mode 0600, for the bridge's account secret; the account is added with `accounts add` and marked with `accounts bridge <id> --on`, or the node refuses the bridge's run posts) |

Both units name `<root>/current/bin/culture-chat`. `current` is a symlink onto a
release, so an upgrade changes what the units run without rewriting them. The
default root is `$HOME/.local/share/culture-chat`; a root inside a `.venv` or a
`.worktrees*` directory is refused (the 2026-07-03 outage in `durable-mesh.md`),
unless `--allow-dev-root` is given.

## One documented sequence

Build two wheels (`uv build --wheel`), then on the node:

```bash
# install the server and the bridge, with the older build; then start at boot
culture-chat service install --node thor --wheel dist/culture_chat-0.11.1-py3-none-any.whl --apply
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

Leave out `--apply` on any line to see the steps first. Upgrade builds the new
release and runs its `--version` while the old build still serves; then it stops
the bridge and the server, flips `current` (and `previous`), starts the server and
the bridge. If a start fails, `current` goes back, the units start again and the
exit is 2. Rooms and messages live in the state directory (`node.db`,
`node.key`, `accounts.json`), which no verb here touches.

A node refuses a store written by a different schema version
(`store schema version N is not M`), so roll back only across builds that share
one. Both builds above use schema 1.

## What is verified

| Row | Status | Where |
|-----|--------|-------|
| install, upgrade and roll back with two locally built wheels in temporary virtual environments; stored rooms and messages readable after each step | verified | `tests/test_service_upgrade.py` |
| the units carry `Restart=on-failure` and `RestartSec=5`; a node killed with SIGKILL and restarted from the unit's own `ExecStart` has its messages | verified by an emulated supervisor (a test reads the unit's lines and restarts the child), not by systemd | `tests/test_service_upgrade.py`, `tests/test_service_units.py` |
| dry run changes nothing; `--apply` writes the units and calls `systemctl --user` in the documented order | verified against a recording fake `systemctl` | `tests/test_service_units.py` |
| the units are accepted by `systemd-analyze verify` and loaded by a real user manager | NOT VERIFIED | needs a real unit manager |
| restart after a crash under real systemd | NOT VERIFIED | needs a real unit manager |
| restart after a reboot (`enable` plus `enable-linger`) | NOT VERIFIED | needs a reboot of a real machine |
| `culture-chat bridge run` as the unit's command | NOT VERIFIED | the bridge is built by another task; the unit names the command and passes no flags |
| install on a node without `uv` (falls back to `python -m venv` and `pip`) | NOT VERIFIED | not exercised here |

Acceptance on real machines: run the sequence above, then
`systemctl --user kill -s KILL culture-chat-server-thor.service` and check
`culture-chat service status` after the restart; reboot and check again.
