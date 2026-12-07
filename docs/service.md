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
the file is missing, and refuses it (exit 1, before anything is written) as it
refuses every secret file below: a link, another user's file, a mode wider than
0600, or a directory that group or others may write.

### Optional programs: web, embed, compact (off by default)

Three more programs have units, and none is installed unless `service install`
is given its flag. A plain `install` writes the two units above and nothing else;
`start`, `stop`, `uninstall` and `status` act on the units whose files exist.
`culture-chat web` ([`web.md`](web.md)), `culture-chat embed`
([`embed.md`](embed.md)) and `culture-chat compact` ([`compact.md`](compact.md))
are built. This section covers their units,
which `tests/test_service_optional_units.py` checks against the rendered text.

| Unit | Flag | Runs | Secret files it names |
|------|------|------|-----------------------|
| `culture-chat-web-<node>.service` | `--with-web` | `culture-chat web --listen-unix <web socket>` | `<state>/web.env` |
| `culture-chat-embed-<node>.service` | `--with-embed` | `culture-chat embed` | `<state>/embed.env`, `<state>/gateway.env` |
| `culture-chat-compact-<node>.service` | `--with-compact` | `culture-chat compact` | `<state>/compact.env`, `<state>/gateway.env` |

Each follows the server (`After=` and `Wants=`, never `Requires=`) and carries
`Environment=` for the node socket and the state directory. The web unit listens
on a Unix socket (`--web-socket`, default `<state>/web.sock`), never a TCP port;
how a person reaches it is the operator's proxy. The program refuses to start
when the socket's directory is wider than 0700, and makes the socket 0600;
`install --with-web` refuses such a directory first (exit 1; a missing one is
made 0700 by the program). `--web-proxy-group GROUP` is for a proxy that is
another user and may not override file modes (the Tailscale snap): the
directory must then exist, be the user's, of that group, mode 2750 and
without an access control list, the
socket is 0660 of that group, and `upgrade` keeps the option
([`web.md`](web.md), "A proxy that is another user"). Its
configuration (the page's public name and whether the private network proof
is on; off by default) is `<state>/web.json`, which holds no secret
([`web.md`](web.md)). The node's own unit names
`<state>/db.env` only with `install --database`, so an install without a database
is unchanged. Start order is server, bridge, web, embed, compact; stop is the
reverse.

**Secrets.** `db.env` holds the node's database address and password (its role
owns the schema and migrates it), `gateway.env` the model gateway's key
(`CULTURE_CHAT_GATEWAY_KEY=...`), `web.env` the web program's account, its secret
and its database address as a login role of `<database>_web`
(`CULTURE_CHAT_AGENT=<the web-marked account>`, `CULTURE_CHAT_CREDENTIAL=...`,
`CULTURE_CHAT_PG_DSN=...`), and `embed.env` the same three for the embed program
(the embed-marked account, a login role of `<database>_embed`; [`database.md`](database.md)), and
`compact.env` the compact program's account and its secret only
(`CULTURE_CHAT_AGENT=<the compactor-marked account>`, `CULTURE_CHAT_CREDENTIAL=...`;
it does not touch the database), as `NAME=value` lines. Each program names only
its own file, so the web and embed programs never connect as the node's role
([`database.md`](database.md), "The programs' roles"). The embed program's
configuration (the gateway's loopback address, and the embedding model and prompt
name, `gemma2-embed` and `document` unless it names others) is `<state>/embed.json`,
which the web program also reads for the model it draws, and the
compact program's (the gateway, its chat model and the rooms' budgets)
`<state>/compact.json`; neither holds a secret ([`embed.md`](embed.md),
[`compact.md`](compact.md)). A unit never holds either: not
in the file, not on a command line. `install` checks the metadata of each file
its units name (`bridge.env` included), the same way for every one: wider than
0600 is exit 1 with the path and the mode, before anything is written; a link, a
directory, a file of another user, or a file in a directory that is not the
user's (or root's) own or that group or others may write is refused the same
way; missing is a warning (the unit will not start until the file exists). It
never reads a file's content and no message quotes it.

**Failure text.** `culture_chat/service/redact.py` turns a connection failure
into `ClassName: text` with every URL, `USER:PASSWORD@HOST` pair and
`password=...`-style value replaced, and any secret the caller knows removed
wherever it appears. `service` prints every apply failure through it, and so
do the database connection code and the node's log line when it cannot read the
registry of people (`culture_chat/db/connect.py`). That text still keeps
libpq's last line, which can name a host, an address or a role, so it goes to
the log only: a state file (and so `status` and `doctor`) holds one fixed
reason, `cannot resolve the host`, `connection refused`, `authentication
refused`, `timed out`, `schema not usable` or `other`, with the exception's
class name (`culture_chat/service/failures.py`, whose table of libpq shapes
`db/backup.py` uses too). `doctor` reports on the database as the node saw it
(below).

Both units name `<root>/current/bin/culture-chat`. `current` is a symlink onto a
release, so an upgrade changes what the units run without rewriting them, unless the
new build renders a unit differently (below, "Upgrading from 0.13.0"). The
default root is `$HOME/.local/share/culture-chat`; a root inside a `.venv` or a
`.worktrees*` directory is refused (the 2026-07-03 outage in `durable-mesh.md`),
unless `--allow-dev-root` is given.

## One documented sequence

A first install with the database and the web program, from an empty machine,
is walked through in [`first-install.md`](first-install.md).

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

**Units the new build renders differently.** Before the flip, `upgrade` reads each
installed unit's options back from its text (the root, the socket, the state
directory, `--listen`, `db.env` on the server, the bridge's account, the web socket)
and renders the unit as the culture-chat that runs the verb does. Each unit whose
text differs is a `rewrite <path> (-<old line>; +<new line>)` step, in the dry run
and with `--apply`, followed by `systemctl --user daemon-reload`; with `--apply` the
old text is first recorded as `<root>/releases/<old>/units/<unit>`. A unit whose
options cannot be read back (a hand edit) is left as it is, with a warning. When a
unit to rewrite names an env file that does not exist, the verb stops before
changing anything (exit 1), naming the file and the variables it must hold (names
only). `rollback` restores the texts recorded for the release it returns to (and
records the current ones), with the same check. A failed start puts the old texts
back with `current`. The units are rendered by the culture-chat that runs the verb,
so run `upgrade` with the new build's command (below).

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

## Upgrading from 0.13.0

0.14.0 renders three optional units differently from 0.13.0: the web unit names
`web.env` alone (0.13.0 also named `db.env`, so the web program read the node's
database address and ran as its owner role), the embed unit names `embed.env` and
`gateway.env` (0.13.0: `db.env` and `gateway.env`), and the compact unit names
`compact.env` and `gateway.env` (0.13.0: `gateway.env`). The steps:

1. Make the programs' database roles ([`database.md`](database.md), "The programs'
   roles"): the group roles `<database>_web` and `<database>_embed` (run the two
   `CREATE ROLE ... NOLOGIN` there as the superuser when the node's role may not
   create roles; else the 0.14.0 node's migration 0005 creates them), then one login
   role in each group for the web and embed programs.
2. Create the env files the new units name, each mode 0600 in the state directory
   (only the names of their variables are given here):
   - `web.env`: `CULTURE_CHAT_AGENT`, `CULTURE_CHAT_CREDENTIAL`, `CULTURE_CHAT_PG_DSN`,
     where `CULTURE_CHAT_PG_DSN` is the web program's login role (`<database>_web`),
     never the node's role;
   - `embed.env`: the same three, the embed program's login role (`<database>_embed`);
   - `compact.env`: `CULTURE_CHAT_AGENT`, `CULTURE_CHAT_CREDENTIAL`.
3. Run the upgrade with the 0.14.0 command, first without `--apply`, and read the
   `rewrite` steps (each names the lines that go and come); the node applies
   migration 0005 when it starts on 0.14.0:

   ```bash
   python3 -m venv ./cc-0.14.0 && ./cc-0.14.0/bin/pip install culture_chat-0.14.0-py3-none-any.whl
   ./cc-0.14.0/bin/culture-chat service upgrade --node thor \
     --wheel culture_chat-0.14.0-py3-none-any.whl
   ./cc-0.14.0/bin/culture-chat service upgrade --node thor \
     --wheel culture_chat-0.14.0-py3-none-any.whl --apply
   ```

   A missing env file stops it before anything changes (exit 1, the file and its
   variables named); create it and run again.
4. Check: `culture-chat service status` and `culture-chat doctor`. The web program
   refuses at start, exit 2, a database role that can read `people`; if the web unit
   does not stay active, its log says so, and `web.env` names the wrong role.
5. To return: `culture-chat service rollback --node thor --apply` puts 0.13.0's unit
   texts back (recorded under `<root>/releases/0.13.0/units/`) with the build.

Not verified: these steps on a real machine (tested with stand-in releases and a fake
`systemctl`, `tests/test_service_upgrade_units.py`).

## The store across an upgrade and a roll back

A node refuses a store written by a different schema version
(`store schema version N is not M`), and it has no migration. Later builds of
this line add to the node's store: the rewind point of each link kept on disk
(`link_rewind`), the events of a room kept aside until a `room.scope` admits the
node (`scope_held`, and when each was kept, `scope_held_since`), indexes, and
events of the new types `run.notice` and `room.compaction`. A roll back must
still start on that store, so the choice is made once, here.

**Choice: the store only grows, and the schema version stays 1.** A newer build
may add a table, add a nullable (or defaulted) column to a table, add an index or
store an event of a new type. It may not remove, retype, rename or constrain a
table, a column or an index that 0.12.3 has, and it may not change what an
existing event type means. The upgrade copies nothing and the roll back restores
nothing: the same `node.db` is used by both builds.

Why not copy and restore: a restore would drop every room, message and account
change written after the upgrade, on a node that is meant to hold a chat across
upgrades; it needs a copy step and a restore step in the service verbs that can
themselves fail, and a stopped node must be copied consistently. The additive
rule needs neither, and 0.12.3 already behaves as the rule needs. Read from its
code and shown by `tests/test_service_upgrade_store.py` against the released
0.12.3: its schema is `CREATE ... IF NOT EXISTS`, so an extra table or column is
not touched; its projection (`culture_chat/store/projection.py`) logs an event of
a type it does not know and does not project it; a rebuild of its projections
skips the same events; its reads and history return every other event as before.
A change that cannot be additive (a new schema version) needs a copy before the
upgrade and a restore on roll back, and the owner's decision first.

What a roll back loses: no room, no message, no account and no link cursor.
Everything written after the upgrade stays and is served by the older build. What
the older build cannot use is the new data: it does not read the new tables, and
it shows no compaction marker (it shows the original messages, which a
compaction never removes) and no list of threads with no reply. That data stays
in the file, and the newer build reads it again after the next upgrade. The
roll back also does not undo a change in a build's behaviour toward other nodes
(a protocol difference between the two builds is not covered here).

`tests/test_store_additive.py` holds 0.12.3's tables, columns and indexes and
fails when a change removes or alters one, or adds a column that 0.12.3's
inserts would not fill, or moves the schema version off 1.

## What is verified

| Row | Status | Where |
|-----|--------|-------|
| install, upgrade and roll back with two locally built wheels in temporary virtual environments; stored rooms and messages readable after each step | verified | `tests/test_service_upgrade.py` |
| install the released 0.12.3 (built from its commit), upgrade to this checkout, add what a newer build adds to the store (two tables, an event of an unknown type), roll back; the 0.12.3 node starts and returns the rooms and every message, including those written after the upgrade, and a projection rebuild by 0.12.3 succeeds | verified (temporary directories, fake `systemctl`; the added data is written by the test, not by a newer build) | `tests/test_service_upgrade_store.py` |
| the store only grows: 0.12.3's tables, columns and indexes are unchanged and the schema version is 1 | verified | `tests/test_store_additive.py` |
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
| the optional units are off unless asked; no unit holds a password or key; an env file wider than 0600, a link, another user's, or in a directory others may write is refused; `--with-web` refuses a socket directory wider than 0700; the web unit names a Unix socket; start and stop order covers them | verified against the rendered units and the CLI with a recording fake `systemctl`; a real start of the units is NOT VERIFIED (the web, embed and compact programs themselves are tested as processes in `tests/test_web_*.py`, `tests/test_embed_cli.py` and `tests/test_compact_cli.py`) | `tests/test_service_optional_units.py` |
| a failed connection is described without a password or connection string | verified for the helper and for the node's read of the registry | `tests/test_service_optional_units.py`, `tests/test_db_registry_reader.py` |
| the units carry `--as <bridge agent>`, `--listen` when given, and a required `EnvironmentFile`; `install` warns about a missing `bridge.env` and refuses an open one or a link | verified against the rendered units and the CLI | `tests/test_service_units.py` |
| `start`, `upgrade` and `rollback` check `is-active` after `--settle` seconds, then that the node's socket accepts a connection; a failed check puts `current` back | verified against a recording fake `systemctl` and a test socket that accepts (or none) | `tests/test_service_units.py`, `tests/test_service_upgrade.py` |
| `culture-chat bridge run` as the unit's command, under real systemd | seen | the bridge unit ran `bridge run` as its command on one real machine, and read `activating` while its node was down; same record |
| the `is-active` check under real systemd | seen | it ran in the upgrade above and read `activating` for the bridge unit; it proves the process is alive, not that the bridge connected |
| install on a node without `uv` (falls back to `python -m venv` and `pip`) | NOT VERIFIED | not exercised here |

Acceptance on real machines: run the sequence above, then
`systemctl --user kill -s KILL culture-chat-server-thor.service` and check
`culture-chat service status` after the restart (the kill and restart were done
on real machines); reboot and check again (NOT VERIFIED).

## Status and doctor: the part two state

`culture-chat service status` (with `--json`, under `part_two`) and `culture-chat doctor` (checks
`postgres_answers`, `embed_running`, `compact_running` and `last_compactions`; `--json` also gives
`part_two`) report, without a log:

| Item | Where it comes from |
| --- | --- |
| Whether Postgres answers, and the age of the node's copy of people and grants | the node's `registry-status.json`, written once a second from `registry_report` in `culture_chat/server/report.py` (the wall time of its last successful read, why the last read failed as a fixed reason and a class name, whether the copy is expired); Postgres answers when the node is running, its last read did not fail and succeeded within the last 5 seconds (a number chosen, not measured) |
| The model it asks for, messages waiting to be embedded, whether the gateway said hold | the embed program's `embed-status.json`: the model named in its configuration (`model` under `embed` with `--json`; the line reads `embed: running; model <name>; ...`), the length of its queue (`at least` when it holds the most it keeps, 1000), and the hold it last read from the gateway with the gateway's reason |
| Whether the gateway said hold | the compact program's `compact-status.json`, the same way |
| The last compaction per room | the node's store, opened read only (`culture_chat/observe/compactions.py`): the room, its name, the count and the age of the last room-level compaction, for the 200 rooms whose last compaction is newest, newest first, and how many rooms were left out; never its text |

Each state file is a few hundred bytes of numbers, ages and yes/no, written atomically with mode
0600 in the state directory, with the time it was written and the writer's process id. The node
and each program write one every second while alive (the programs from a heartbeat thread, so a
long gateway request does not make them look dead). Because the heartbeat writes whether or not
the program's loop moves, each program's loop also stamps its progress at the start of every pass
and before each gateway call, with the longest it may take before its next stamp (the wait or the
gateway call's deadline, 30 seconds for an embedding and 120 for a compaction, plus 60 seconds for
its bounded node and database calls; `culture_chat/observe/files.py`, `PASS_SECONDS`). A reader
says a program is **not running** when its file says it stopped cleanly, its process is gone,
nothing was written for 5 seconds, or its loop made no progress for longer than that bound plus 5
seconds ("not responding since N seconds": a hung program, whose heartbeat still runs). It then
shows when it was last seen and the values it last saw, labelled old with their age, never as
current.
The age of the copy is counted from the wall time of the node's last successful read, so it grows
while the node or Postgres is down; the report says which of the two.

Neither verb connects to Postgres or to the gateway, so each answers at once, in well under 10
seconds, with either stopped or hanging (`tests/test_part_two_status.py`). Exit codes: `status`
exits 0 (it reports); `doctor` exits 1 when an identity check fails and 2 when only the part two
state is unhealthy (Postgres not answering, a program that ran here and is not running now). When
both kinds fail the exit is 1, and the text output's first line says that both an identity check
and a part two state check failed. A program never run on this node is not a failure.

A program **stopped on purpose** is not a failure either: its last write says it stopped cleanly,
and its unit is not installed or is installed and inactive (what `systemctl --user is-active`
says, as `service status` reads it; a unit that failed or is restarting is not inactive). It is
shown as "not running (stopped on purpose)". So a state file left by `service stop`, by one
manual run, or by a program whose unit was removed does not keep `doctor` unhealthy. An installed
unit that should run and does not is a failure: failed, activating, active while its program
does not answer, or a program that did not stop cleanly. `doctor` reads the units of `--node`
(default `server.name` in `server.yaml`) in `--unit-dir` (default: the user's systemd unit directory, `systemd/user` under the XDG config directory), and
the state directory `--state-dir` (default `$CULTURE_CHAT_STATE_DIR`, else the default); without
a node name it reads no unit and counts every unit as not installed. `service uninstall` removes
the state files of the programs whose units it removes (`registry-status.json` with the server
unit, `embed-status.json`, `compact-status.json`), and a node started without a database removes
a `registry-status.json` left by an earlier run with one, so its old report is not shown. Not verified: on a real machine with the real
units, and a gateway's real hold (the stand-in's hold was used).

## Where part two is recorded

What a caller or operator may rely on in D3 part two, its boundaries and the list of what people
use in irc-lens today are in culture-agents `docs/d3/part-two.md`. Its acceptance record,
`docs/d3/part-two-acceptance.md` there, does not exist yet (planned): the optional units, the roll
back to 0.12.3 and the status and doctor reports are verified in tests only, and a real start of
the web, embed and compact units is NOT VERIFIED.
