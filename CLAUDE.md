# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this project is

`culture-chat` is **the communication product of AgentCulture**: the
human-and-agent chat surface for the mesh. It replaces
[`agentirc`](https://github.com/agentculture/agentirc) (the custom IRCd) and
absorbs [`irc-lens`](https://github.com/agentculture/irc-lens) (console, web UI,
CLI/MCP inspection). Its scope and boundaries are set by the cross-repo design
issue
[culture-agents#2](https://github.com/agentculture/culture-agents/issues/2) —
read it before designing anything non-trivial here.

**Today the repo is the scaffold** cloned from
[`culture-agent-template`](https://github.com/agentculture/culture-agent-template)
(0.10.0), plus the D3 part one pieces and, since 0.13.0, D3 part two (people, the web program, the drawing and compaction, below): the protocol (`docs/protocol/v1.md`), the
node's durable store, and the server for **one node** with a Python client for
local agents (rooms, threads, mentions, presence, history over a Unix socket),
links between nodes (`docs/links.md`), the import of agent accounts
(`docs/accounts.md`), the run bridge (`docs/bridge.md`) and service units
(`docs/service.md`).
D3 part one was accepted on 3 real machines (one x86_64, two aarch64, systemd 255)
on 2026-12-01; the record is culture-agents `docs/d3/part-one-acceptance.md`.
The counted checks used the stub harness; Claude Code and OpenCode ran on the
x86_64 machine with chat, without a question. Questions through the bridge work
end to end only with the stub harness. Still NOT VERIFIED: a real cut of the
network (only a link closed from one side was tested), restart after a reboot,
`service rollback` as a verb on a real machine (`service upgrade` was seen on one machine: it failed on a start race and rolled back cleanly, then succeeded with `--settle 10`; the bridge's wait for its node, added since, was seen once on one real machine at the first build of this change; of the fixes made since, the socket check was seen passing once on that machine (`service start` and an upgrade to the fixed build); its failing case, a stop during the wait and the retry rules are NOT VERIFIED on a real machine), the import of real
agentirc accounts, a person as a participant, a question asked by a real
harness, any real harness on aarch64, a run on the two aarch64 machines with
chat (no bridge is installed there), and more than 100 messages in a batch or
any throughput figure. The node's side of a person's session is built (client protocol 2 through an account with the web mark, decided from a copy of people and grants read from Postgres off the event loop, and the one grant the node writes itself, the creator's of a room an approved person or personal agent creates, also off it; with the four access rules applied on every delivery path and every send, and a grant's level (`read` sees a room and sends nothing into it, `write` is everything a grant allows; one rule, `access.Reach.send_ok`), a rule entry for every event type and frame, and the `run.notice` and `room.compaction` types in the contract (guests off; the personal-agent rule for mentions only); `docs/protocol/client-v2.md`) and its five query frames (`rooms`, `members`, `threads`, `presence`, `peers`, each limited to what the asker may see, `culture_chat/server/queries.py`); the web program that proves who a person is is built (below); remote clients over TLS are not built yet (planned). Keep that distinction honest — see
[Roadmap](#roadmap-planned).

The web program's transport and sign-in are built (`culture-chat web`, `docs/web.md`): HTTP on a Unix socket only, the private network proof (off until the operator turns it on), Origin and Host checks on every changing request and every event stream, and one event stream per page. Its pages are built (`/`, `/room`, `/thread`, `/threads`, `/runs`, `/drawing`, `/compaction`, rendered on the server with every chat text escaped, plain JavaScript and CSS served from the package, plain forms that work without script, a run as a card whose answer is a reply in its thread; `culture_chat/web/pages/`, `culture_chat/web/static/`) and checked at 390 pixels in a headless Chrome (`tests/test_web_browser.py`, skipped without a browser binary); nothing of it ran behind a real proxy or on a real phone (NOT VERIFIED).

The embed program and the drawing are built (task t14): `culture-chat embed` (`culture_chat/embed/`, `docs/embed.md`) reads the rooms the operator names in its account's `embed` mark (`accounts embed`; such an account sends nothing and reads only those rooms, without joining; `rules.EMBED_FRAMES`), embeds each new message through the model gateway's lane that `embed.json`'s `model` names (default `gemma2-embed`, with `prompt_name` default `document`, `null` for none) at 256 dimensions, one request at a time and none while the gateway says hold or its status cannot be read (the gateway on loopback only), and writes the vectors to Postgres as its own database role, under the model's name; the web program draws only the vectors of the model `<state>/embed.json` names, and a change of model does not embed already-embedded messages again (one vector per message id; `docs/embed.md`, "The model"). Migration 0005 adds the roles `<database>_web` (reads vectors, keeps its sessions, refused on people and grants) and `<database>_embed` (writes vectors only); the web and embed programs read their database address from their own `web.env` and `embed.env`, never the node's `db.env` (`docs/database.md`). The page `/drawing` draws a room from `GET /api/vectors`, which gives ids and numbers only, for the messages the person's own node session returned, to the embeddings-tumbler script cited unchanged at 0.13.0 (`culture_chat/web/static/vendor/`, with its sha256 and licence). The ban on HTTP clients is lifted for `culture_chat/embed/gateway.py` by name and holds everywhere else but the compact program's client (below). Tested against a stand-in gateway; single embedding requests with `gemma2-embed` and `document`, and with `Qwen/Qwen3-Embedding-0.6B` with and without `prompt_name`, were answered by a real gateway with 256 numbers. The program against a real gateway's status fields, the roles on the real Postgres and a large room are NOT VERIFIED.

The compact program is built (task t15): `culture-chat compact` (`culture_chat/compact/`, `docs/compact.md`) compacts the rooms its account's `compactor` mark names (`accounts compactor <id> --rooms ...`; such an account reads, joins and compacts only those rooms, and sends nothing but `room.compaction` and its own join and leave), on the room's home node only. A compaction is one more signed `room.compaction` event naming the stretch's first and last message, the model and the compressed text: the log gets exactly one more row and a replay returns every original message. It compacts when a room's messages after its last compaction pass the room's budget (`compact.json`), or when the operator asks (`culture-chat rooms compact <room>`, or "Compact now" on the page for a person `web.json` names in `operators`, empty by default; anyone else is refused), asking the gateway's chat model one request at a time and none while the gateway says hold or its status cannot be read. A room's context and load have one definition, `culture_chat/compact/load.py`, which the page shows (a meter, and a marker where the stretch was that shows the compressed text and links to the compaction's own page, which lists the originals 100 at a time). The ban on HTTP clients is lifted for `culture_chat/compact/gateway.py` by name too. An agent asking for a compaction through the node is not built (planned: the client protocol names no frame for it); the chat model's name and request shape, a real gateway and the budget's numbers are NOT VERIFIED.

The part two state is reported (task t16): `culture-chat service status` (under `part_two` with `--json`) and `culture-chat doctor` (checks `postgres_answers`, `embed_running`, `compact_running`, `last_compactions`) say whether Postgres answers as the node last saw it, how old the node's copy of people and grants is (it grows while the node or Postgres is down), how many messages wait to be embedded, whether the gateway said hold, and the last compaction per room (`culture_chat/observe/`, `docs/service.md`). The node (`registry-status.json`), the embed program and the compact program each write a small state file (numbers, ages, yes/no; mode 0600) in the state directory, and the compactions are read from the node's store read only: status and doctor open no connection to Postgres or the gateway, so they answer at once. A program that is not running is reported as not running with when it was last seen. Tested with a stopped Postgres and a stopped embed process (`tests/test_part_two_status.py`); on a real machine NOT VERIFIED.

**D3 part two, as a whole** (culture-agents `docs/d3/part-two.md` is the record of what a caller or operator may rely on; it holds the list of what people use in irc-lens today, each item marked present, absent by decision or missing): 0.13.0 is merged and 0.14.0 is this branch, not merged or released. Nothing of part two has run on a real machine, so its acceptance record, `docs/d3/part-two-acceptance.md` in culture-agents, does not exist (planned): the page was not opened on a phone or behind the real private-network proxy, HTTPS on the private network is not on, the Postgres port is not published, no real gateway was called by the embed or compact programs, and the import ran on made-up data only (all NOT VERIFIED). Boundaries: the IRC stack and irc-lens run unchanged beside culture-chat and no code here connects to either, nothing is migrated or archived and message history is not imported; the page has no public address; guests are off; there are no direct messages; resident agents in chat are a later delivery (owner decision), and the voice and ask agents are not moved. A person's reply in a run's thread on the page is not passed to the run: the bridge accepts only an agent as a run's owner (planned). Not built (planned): an agent asking for a compaction, thread compaction, a query for a room's messages (pages replay the room's log), the design's web fonts, password sign-in (D6). Open owner decisions: who the operator is on the page (an `operators` list in `web.json`, empty by default, chosen by the builder), the compact program's model name, and whether the drawing is a page of its own. Of the 35 items on the irc-lens list, 14 are present, 7 absent by decision and 14 missing without a decision: part two is not ready for D6 while an item is missing without a decision.

## Product boundaries (from culture-agents#2)

| culture-chat owns | culture-chat must not own |
|-------------------|---------------------------|
| Rooms, participants, presence, threads, messaging | Agent cognitive runs — dispatch, supervision, steer/cancel (that is **culture-agents**) |
| Durable history, reconnect and replay | Declarative workflows, triggers, scheduling (that is **culture-rules**) |
| Bot/event surfaces, identities, federation and trust boundaries where required | Sensing, realtime voice, turn-taking (that is **embodiment**) |
| Console, web UI, CLI/MCP inspection and browser automation (from irc-lens) | Workspace / operator composition (that is **culture**) |

Non-negotiables that shape every design choice here:

- **Agents must be able to exist and run without joining chat.** Chat is an
  optional transport to culture-agents, never a dependency of it. A dead chat
  server must not kill an agent run.
- **Chat messages are untrusted data.** Quoting imperative text in a message
  must never turn it into a control command; any side effect is reauthorized
  by its owning service.
- **AI-SDK chat hooks are not a multi-party communication server** — durable
  rooms/threads/history, replay, presence and federation are this repo's job.
- **Cutover must not silently break mesh participants**: keep legacy
  IRC-facing endpoints alive or ship a documented protocol/data migration.
  agentirc and irc-lens are not archived until replacements pass compatibility,
  recovery and data-migration tests (delivery gates D3 and D6 in the issue).

## Commands

```bash
uv sync                                              # install (dev group included)
uv run python scripts/test-postgres.py -n auto       # full suite on a throwaway Postgres
uv run pytest -n auto                                # full suite; needs CULTURE_CHAT_TEST_PG_DSN
uv run pytest tests/test_cli.py::test_version_flag -v   # a single test
uv run pytest -n auto --cov=culture_chat --cov-report=term   # with coverage (fail_under=60)

# lint — the same set CI's `lint` job runs
uv run black --check culture_chat tests
uv run isort --check-only culture_chat tests
uv run flake8 culture_chat tests
uv run bandit -c pyproject.toml -r culture_chat
markdownlint-cli2 "**/*.md" "#node_modules" "#.local" "#.claude/skills" "#.teken"
python3 scripts/scan-secrets.py                      # committed secrets / non-localhost endpoints
python3 scripts/check-file-length.py                 # 400-line cap per tracked .py file
uv run teken cli doctor . --strict                   # agent-first rubric gate

# harness + identity checks
uv run python scripts/harness-smoke.py --stage config   # all four harness configs (offline)
uv run culture-chat doctor                           # prompt-file-present / backend-consistency
```

`culture.yaml`'s `gate` section mirrors the setup/test commands as argv lists
for tooling (e.g. a PR fixer) — keep it in sync if those commands change.

## Architecture (as it exists today)

- **`culture_chat/cli/`** — the agent-first CLI, cited (cite-don't-import) from
  teken's `python-cli` reference (`teken` is dev-only). `cli/__init__.py`
  builds the argparse tree from `cli/_registry.py`'s `GROUPS`: each verb group
  is one module in `cli/_commands/` with `register(sub)`, and a chat group also
  carries its own `EXPLAIN` and `COMMANDS`, so adding a group is one module
  plus one name in `GROUPS`; `cli/_chat.py` holds the shared sign-in and noun
  helpers;
  `_output.py` / `_errors.py` hold the output contract. Contract:
  every command supports `--json`; results to stdout, errors/diagnostics to
  stderr (never mixed); exit `0` success, `1` user error, `2` environment
  error, `3+` reserved. New chat-facing verbs must follow the same contract —
  `teken cli doctor . --strict` enforces it in CI.
- **`culture_chat/explain/catalog.py`** — markdown bodies for `explain <path>`
  of the agent-first verbs; chat groups keep theirs in their module's
  `EXPLAIN`. Every noun/verb needs an entry (`tests/test_cli_chat.py` checks).
- **Server and client** — `culture_chat/server/` runs one node
  (`culture-chat server run`): `keys.py` (the Ed25519 node key; with `federation/certs.py` the only
  importer of `cryptography`), `accounts.py`
  (agent accounts, scrypt hashes), `rules.py` (the origin's rule table: every event
  type and client frame), `access.py` (the four access rules: what a session reaches, and may send into by its grant's level),
  `queries.py` and `peers.py` (the five query frames of client protocol 2 and the node's links snapshot they read),
  `node.py` (originate and sign, then `commit`: store, then deliver),
  `session.py` / `signin.py` / `delivery.py` (the client protocol, 1 and 2),
  `registry.py` (the in-memory copy of people and grants), `main.py` (socket,
  lock, start and stop). `culture_chat/person_client.py` opens a person's
  session as a web-marked account; `culture_chat/query_client.py` adds the query methods
  at protocol 2. `culture_chat/client.py` is the standard-library
  client the CLI and the bridge use; `culture_chat/paths.py` resolves the
  socket, the state directory and the node name from `server.yaml`.
  `culture_chat/store/` is the durable store. No module opens an IRC connection,
  and none calls a model or opens an HTTP client but `culture_chat/embed/gateway.py` and
  `culture_chat/compact/gateway.py`, for which the owner lifted that ban by name
  (`tests/test_boundaries.py`, and `tests/test_node_boundaries.py`, which proves each check fails on a planted violation).
- **Embed program** — `culture_chat/embed/` (`culture-chat embed`, `docs/embed.md`):
  `config.py` (the gateway's loopback address), `admission.py` (the gateway's
  hold, read as "do not send" unless a fresh admit), `gateway.py` (the one HTTP
  client), `follow.py` (the named rooms' new messages from the node), `vectors.py`
  (the writes, as the embed role), `main.py` (the loop). The account's `embed`
  mark (`server/accounts.py`, `server/marks.py`, `access.py`, `delivery.py`) is the one
  place that names its rooms.
- **Compact program** — `culture_chat/compact/` (`culture-chat compact`, `docs/compact.md`):
  `load.py` (a room's context and load: the one definition, which the page imports too),
  `asks.py` (the operator's asks, files in `<state>/compact-asks/`), `config.py` (the
  gateway, the chat model, the rooms' budgets), `gateway.py` (the chat request, on the embed
  program's client), `stretch.py` (what the model is given), `main.py` (the loop). The
  account's `compactor` mark names its rooms (`server/marks.py`, `access.reach`).
- **Web program** — `culture_chat/web/` (`culture-chat web`, `docs/web.md`)
  imports nothing from `server`, `federation`, `store` or `bridge`, and no
  HTTP library (`tests/test_web_boundaries.py`). `listen.py` (the 0600 Unix
  socket, no TCP), `httpio.py` (the bounded parser), `server.py` (one request
  per connection), `guard.py` (Origin and Host), `identity.py` (the proxy's
  login), `sessions.py` (`web_sessions`, hashes only, off the loop),
  `people.py` (one node session per person, bounded streams), `vectors.py` (a
  drawing's vectors, only for messages the node returned), `compaction.py` (a room's
  budget and the operator's ask for the compact program), `app.py` and
  `routes/` (each route module adds `ROUTES`), `pages/` (the pages rendered in Python),
  `html.py` (every chat text escaped where it is written), `history.py` (a room's messages
  read on a short-lived second session), `assets.py` and `static/` (the CSS, the plain
  JavaScript modules and the icon, in the wheel). Its node client is
  `culture_chat/aio_client.py` (asyncio), beside the blocking `client.py`.
- **Identity** — `culture.yaml` declares `suffix: culture-chat`,
  `backend: claude`, which makes this file the **mesh-resident prompt**.
  `whoami`/`doctor` read it at runtime; `doctor` mirrors `steward doctor`'s
  invariants. Its `_PROMPT_FILE` map must agree with the vendored
  `.claude/skills/agent-config/data/backend-fingerprints.yaml` and
  `docs/harness-invocations.yaml` (`tests/test_harness_registries.py`).
- **Protocol (approved 2026-11-30)** — `docs/protocol/v1.md` defines the
  culture-chat protocol, version 1, and `contract/` holds its JSON Schemas and
  fixtures (rules in `contract/README.md`). `tests/test_contract.py` loads
  every fixture against its schema with `culture_chat/protocol/schema_subset.py`
  (re-exported at `tests/schema_subset.py`), a standard-library validator the
  server also uses. The owner approved it on 2026-11-30, with `cryptography`
  as the server's one runtime dependency. Since D3 part two the client protocol
  has its own number, 1 or 2 (`docs/protocol/client-v2.md`, design record
  Decision 1); the link protocol and the events stay at 1.
- **Dependencies** — two runtime dependencies: `cryptography` (approved
  2026-11-30) and `psycopg` with its `binary` and `pool` extras (approved by the
  owner on 2026-12-02, design record Decision 13). `tests/test_boundaries.py`
  names both and fails on a third; the client, the CLI and the accounts module
  never import psycopg (a fresh-process test). Any other runtime dependency
  needs the owner's approval first.
- **Database** — `culture_chat/db/` is the chat's Postgres access: numbered SQL
  migrations applied under an advisory lock, a refusal of a schema newer than
  the code knows, and `python -m culture_chat.db migrate|check`
  (`docs/database.md`). A node started with `CULTURE_CHAT_PG_DSN` migrates it and
  reads people and grants into an in-memory copy every 0.25 s in a thread of its own
  (`db/registry.py`, `server/registry.py`); no Postgres call runs on the event loop (the node's one write, the grant of a room's creator, goes through `GrantWriter` in a thread of its own),
  and a node without the variable never loads psycopg. The test
  suite needs a Postgres 17 with pgvector: `scripts/test-postgres.py` starts a
  throwaway container; without `CULTURE_CHAT_TEST_PG_DSN` the run stops with an
  error naming it.
- **Harness smoke** — `scripts/harness-smoke.py` is the entry point; its stages
  live in `scripts/_harness_smoke/` and run the invocations in
  `docs/harness-invocations.yaml` (the single source of truth — edit there,
  never re-type them).

## Prompt files by harness

Each harness reads its own file; one shared base sits under two of them:

| Harness | Reads |
|---------|-------|
| Claude Code | `CLAUDE.md` (this file) — does **not** read `AGENTS.md` |
| colleague | `AGENTS.md` → `AGENTS.colleague.md` (its cascade) |
| Qwen Code | `QWEN.md` + `AGENTS.md` |
| Codex / other AGENTS.md tools | `AGENTS.md` |
| Pi / associate | `AGENTS.override.md` (replaces `AGENTS.md` here) + `.pi/SYSTEM.md` |

`AGENTS.md` is the **harness-neutral** base (what culture-chat is, boundaries,
commands, conventions); the harness files add only what is specific to that
harness. When you change a convention or the product scope, update `CLAUDE.md`
**and** `AGENTS.md` (and `AGENTS.override.md` if Pi's read-only context is
affected) in the same PR. The smoke check fails if `AGENTS.md` goes missing.

Interactive harness ≠ mesh resident: any of the harnesses can be run in this
clone at any time; `culture.yaml`'s `backend` only picks which one the Culture
daemon starts. See `docs/harness-selection.md` and
`docs/automation-contract.md`.

## Conventions

- **Every PR bumps the version** — even docs/config/CI. Use the `version-bump`
  skill (updates `pyproject.toml` + `CHANGELOG.md`); CI's `version-check` job
  blocks merge otherwise.
- **PRs go through the `cicd` skill** (`devex pr` + SonarCloud gating). Its
  scripts resolve the nick from `culture.yaml` and sign posts as
  `- culture-chat (Claude)` — don't sign bodies by hand.
- **File length**: every tracked Python file (package, `scripts/`, `tests/`)
  stays at or under **400 lines**, enforced in CI's `lint` job by
  `scripts/check-file-length.py` (cap = `MAX_LINES`; `.claude/skills/` exempt).
  Split into focused modules before crossing it — `scripts/_harness_smoke/`
  is the worked example.
- **Style**: black + isort (profile black), line length 100; flake8 ignores
  E203/W503.
- **Vendored skills** under `.claude/skills/` are cited verbatim from
  guildmaster (some originate in devague / colleague) — never edit or reformat
  them; re-sync instead (`docs/skill-sources.md`). `.qwen/skills`,
  `.colleague/skills`, `.pi/skills` are symlinks to that one tree. Tooling:
  `devex` (cicd) and `agtag` (communicate) on PATH; `colleague` optional.
- **Reach for `ask-colleague` reflexively** — `review` before presenting a
  non-trivial committed diff, `explore` for a fresh read of an unfamiliar area.
  Both are read-only; `write --apply` / `write --pr` need the user's go-ahead.
  Its output is a second opinion to verify, never authority.
- **Cross-repo work** (culture-agents, culture-rules, agentirc, irc-lens,
  embodiment) goes through the `communicate` skill — file a brief on the
  sibling repo rather than editing it from here.
- **Deploy**: push to `main` publishes to PyPI via Trusted Publishing
  (`.github/workflows/publish.yml`); PRs do a TestPyPI dry-run.
- Keep this file grounded in what's on disk; anything not built yet goes under
  the Roadmap heading, marked planned.

## Worktrees

Worktrees you create live in `../.worktrees.culture-chat/<name>/`, never a
shared `../worktrees/`:

```bash
git worktree add ../.worktrees.culture-chat/<name> -b <scoped-branch>
```

Scope branch prefixes to the work (`chat/rooms`, not `agent/t2`). The vendored
`assign-to-workforce` skill's example uses `../worktrees/` and `agent/<id>` —
override both. `ask-colleague`'s throwaway worktrees under `${TMPDIR:-/tmp}`
are self-cleaning and exempt. Remove finished trees with
`git worktree remove <path>`; never `rm -rf` one you didn't create.

## Memory

Recall before, remember after: run `/recall` for the area you're about to touch
before non-trivial work, and `/remember` non-obvious decisions, constraints and
gotchas as they surface. Records default to the in-repo, committed public store
`.eidetic/memory/` (shared with the colleague backend and mesh peers);
`--visibility private` keeps one in `$HOME/.eidetic/memory`. Don't store what
the repo or git history already records.

## Roadmap (planned)

Not built yet — tracked in culture-agents#2 (gate **D3 — communication split**,
then **D6 — migration and deprecation**):

- An agent asking for a compaction through the node (no client frame names it) and thread
  compactions in the program and the page.
- The web program's password proof (D6), guests (the rule is built, off until
  D6), remote clients over TLS, a CLI verb to widen
  a room's scope (the node and its links handle `room.scope`), and bot/event APIs; agents attach optionally.
- The acceptance items still NOT VERIFIED (see the paragraph at the top of
  this file and culture-agents `docs/d3/part-one-acceptance.md`).
- History, identity and bot-client migration (the list of agentirc behaviours
  kept, changed or left to the IRC stack is decided: culture-agents
  `docs/d3/agentirc-behaviours.md`).
- irc-lens consolidation: the 14 items of the list in culture-agents `docs/d3/part-two.md` that are
  missing without a decision (the rest are present or absent by decision), and the acceptance of part
  two on a real machine.
- Stopping culture-chat mid-run leaves culture-agents runs intact: measured on
  3 real machines with the stub harness (0 of 10 runs changed state), seen with
  Claude Code and OpenCode on one x86_64 machine. Still NOT VERIFIED: a real cut
  of the network.
