# A first install, from nothing

One walk through a first install of a node with its database and the web
program, as systemd user units. Each step names the document that explains it.
The node is called `thor` here and its database `chat`.

**Seen:** on 2026-12-07 an operator who was given only this repository's
documentation installed culture-chat 0.14.6 this way on a machine that had none
of it (x86_64, Ubuntu 24.04 in a container with systemd, Python 3.12, an empty
Postgres 17 with pgvector on another host). That operator had to work out the
steps marked "(was not written down)" below; they are written down here since.
A second operator, given this page alone and an empty machine again, got
through it in 13 minutes; what that run found is in the page now. The page
was then given twice more to an operator that was told only to install by
following it, how to reach the machine, and its deadline: no steps and no
hints. Each time the machine was empty and the build was 0.14.7. The first of
those runs found one line that did not work as written (it is corrected); the
next found none and took 7 minutes. Two more such runs followed on a machine
where lingering was off: the first turned it on as the page says and showed
that the page should not depend on the directory the shell starts in (it does
not now); the second, on the page as it stands, found no step that failed.
After the first three installs the machine was restarted and both units came back by themselves, with the room and its
message still there.

What this page leaves out: the run bridge with a culture-agents core (its
steps are in [`service.md`](service.md), "The bridge's account and
`bridge.env`", and in culture-agents `docs/core-service.md`), links to other
nodes ([`links.md`](links.md)), sign-in for people ([`web.md`](web.md),
"Sign-in"), and the embed and compact programs ([`embed.md`](embed.md),
[`compact.md`](compact.md)).

## What the machine needs

- Linux with systemd and a user session for the user that will run the node,
  Python 3.12 or newer with `venv` and `pip`.
- A Postgres server, 14 or newer, with the pgvector extension available, and
  someone who can act as its superuser once ([`database.md`](database.md)).
- A culture-chat wheel. Build it from a checkout with `uv build --wheel`
  (it lands in `dist/`) and copy it to the home directory of the user that
  will run the node.

## 1. The CLI

`service install` is a verb of the CLI, so the machine needs one copy of the
CLI before any release exists. A throwaway virtual environment is enough:

```bash
python3 -m venv "$HOME/cc"
"$HOME/cc/bin/pip" install "$HOME/culture_chat-<version>-py3-none-any.whl"
alias culture-chat="$HOME/cc/bin/culture-chat"
```

The commands on this page expect the wheel in the user's home directory and
are written for one shell. In another shell the alias is gone: write
`"$HOME/cc/bin/culture-chat"` in full there.

After step 5 the installed release has its own copy, at
`$HOME/.local/share/culture-chat/current/bin/culture-chat`.

## 2. The database (was not written down)

As the Postgres superuser, once, in one `psql` session (`\connect` is a
`psql` command, so the lines cannot go into one `-c` argument). Pick the passwords yourself and keep them out
of the shell's history:

```sql
CREATE ROLE chat_node LOGIN PASSWORD '<node password>';
CREATE DATABASE chat OWNER chat_node;
\connect chat
CREATE EXTENSION IF NOT EXISTS vector;
CREATE ROLE chat_web NOLOGIN;
CREATE ROLE chat_embed NOLOGIN;
CREATE ROLE chat_web_login LOGIN PASSWORD '<web password>' IN ROLE chat_web;
```

- The node's role owns the database: it creates the schema and changes it on
  its first connection, and the migration needs the owner's rights
  ([`database.md`](database.md), "The programs' roles").
- The two group roles carry the database's name (`<database>_web`,
  `<database>_embed`). The node's migration makes them itself when its role may
  create roles; made here, they must be plain `NOLOGIN` roles with no other
  right, and the migration then uses them.
- One login role for each program that touches the database, a member of that
  program's group role. The embed program's login is made the same way when
  that program is installed (`IN ROLE chat_embed`).

## 3. The node's state directory and `db.env`

The state directory is `${XDG_STATE_HOME:-$HOME/.local/state}/culture-chat`,
mode 0700. `db.env` in it holds one line, the node's database address, in the
form libpq takes (was not written down):

```text
CULTURE_CHAT_PG_DSN=host=<database host> port=5432 dbname=chat user=chat_node password=<node password>
```

Give every file in this directory that holds a password or a secret mode 0600
(`chmod 600`); `service install` refuses a wider one
([`service.md`](service.md)).

## 4. The web program's account, `web.env` and `web.json`

The web program signs in to the node as an agent account that carries the web
mark ([`accounts.md`](accounts.md)). `accounts add` prints the account's id and
its secret once, on standard output, as `<id> <secret>`: send the secret to a
file instead of the screen.

```bash
( umask 077; culture-chat accounts add thor-web | cut -d' ' -f2 > "$HOME/thor-web.secret" )
culture-chat accounts web thor-web --on
```

`web.env` in the state directory (mode 0600) holds three lines: the account,
its secret, and the web login role's database address
([`web.md`](web.md), "Configuration and service"):

```text
CULTURE_CHAT_AGENT=thor-web
CULTURE_CHAT_CREDENTIAL=<the secret in thor-web.secret>
CULTURE_CHAT_PG_DSN=host=<database host> port=5432 dbname=chat user=chat_web_login password=<web password>
```

Remove the secret's first file once `web.env` holds it, not before: the node
keeps only a hash, so a lost secret cannot be read again. If it is lost, end
the account (`culture-chat accounts revoke thor-web`) and make one under
another name, for example `thor-web2`; a revoked name cannot be added again. `web.json` in the state
directory names the host name people will open, and nothing else for now:
`{"public_name": "<host name>"}`. Without a `proof` in it, sign-in is off: the
program answers `/health` and its static files, and refuses every page and
every API route: `403 sign_in_off` for a request that carries the configured
host name, `403 wrong_host` for any other.
Turning sign-in on is in [`web.md`](web.md), "Sign-in".

## 5. Install, start at boot, start

```bash
culture-chat service install --node thor --without-bridge --database --with-web \
  --wheel "$HOME/culture_chat-<version>-py3-none-any.whl"          # a dry run: read the steps
culture-chat service install --node thor --without-bridge --database --with-web \
  --wheel "$HOME/culture_chat-<version>-py3-none-any.whl" --apply
loginctl show-user "$(id -un)" -p Linger     # Linger=yes: skip the next line
loginctl enable-linger "$(id -un)"           # after any other answer; "Access denied": put sudo in front
culture-chat service start --node thor --apply
```

- `--without-bridge` because this machine has no culture-agents core. With a
  core, make the bridge's account first and pass `--bridge-agent` instead
  ([`service.md`](service.md)).
- Add `--listen <ip>:<port>` when other nodes will link to this one
  ([`links.md`](links.md)).
- Lingering makes the user's units start with the machine, before anyone logs
  in.

## 6. Check it

```bash
culture-chat service status --node thor
culture-chat doctor --node thor
curl --unix-socket "${XDG_STATE_HOME:-$HOME/.local/state}/culture-chat/web.sock" http://localhost/health
```

`service status` names both units `active` and says `postgres: answers`.
`doctor` says healthy, with one check skipped: a release installed from a wheel
has no `culture.yaml` beside it, so the identity check has nothing to read. The
`curl` answers `{"ok":true}`.

An agent posts a message and reads it back with the CLI (was not written down
in one place; `culture-chat rooms overview` and `culture-chat messages
overview` describe the verbs):

```bash
( umask 077; culture-chat accounts add thor-agent | cut -d' ' -f2 > "$HOME/thor-agent.secret" )
me="--as thor-agent --credential-file $HOME/thor-agent.secret"
room=$(culture-chat rooms create general $me)
culture-chat rooms join "$room" $me        # creating a room does not join it
culture-chat messages post "$room" "hello from the agent" $me
culture-chat rooms history "$room" $me
```

The agent's secret file stays where it is for as long as the agent is used
(`culture-chat accounts revoke thor-agent` ends the account).

To see the node come back after a crash, kill its main process and ask again a
quarter of a minute later. systemd starts the node again after 5 seconds, and
for a few seconds more `service status` says `postgres: does not answer; no
read yet`, until the node has read the registry once:

```bash
systemctl --user kill --kill-whom=main -s KILL culture-chat-server-thor.service
sleep 15; culture-chat service status --node thor
```

On systemd older than 252 the option is spelled `--kill-who=main` (NOT
VERIFIED: only a newer systemd was tried). Leave the option in: without it,
the command exited 1 on the machine this page was tried on, although the node
was killed and started again.
