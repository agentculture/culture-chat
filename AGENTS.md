# AGENTS.md

Shared, **harness-neutral** project guidance for `culture-chat`. Read by
colleague (first layer of its cascade, before `AGENTS.colleague.md`), Qwen
Code (alongside `QWEN.md`), and AGENTS.md-native tools such as Codex. Claude
Code reads `CLAUDE.md` instead, and Pi's `AGENTS.override.md` replaces this
file for this directory — so keep it free of any one harness's tool names or
permissions; those belong in the harness's own file.

## What this project is

`culture-chat` is the communication product of AgentCulture: the
human-and-agent chat surface for the mesh. It replaces `agentirc` (the custom
IRCd) and absorbs `irc-lens` (console, web UI, CLI/MCP inspection). Scope and
boundaries come from
[culture-agents#2](https://github.com/agentculture/culture-agents/issues/2).

**Today the repo is the scaffold** from `culture-agent-template`: an
agent-first CLI (identity and introspection verbs, and the chat verbs), the mesh identity
(`culture.yaml`: `suffix: culture-chat`, `backend: claude`), a vendored skill
kit, and CI/deploy, plus the node's durable store and the server for one
node with a Python client for local agents,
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
any throughput figure. The node's side of a person's session is built (client protocol 2 through an account with the web mark, decided from a copy of people and grants read from Postgres off the event loop, and the one grant the node writes itself, the creator's of a room an approved person or personal agent creates, also off it; with the four access rules applied on every delivery path and every send, and a grant's level (`read` sees a room and sends nothing into it, `write` is everything a grant allows; one rule, `access.Reach.send_ok`), a rule entry for every event type and frame, and the `run.notice` and `room.compaction` types in the contract (guests off; the personal-agent rule for mentions only); `docs/protocol/client-v2.md`) and its five query frames (`rooms`, `members`, `threads`, `presence`, `peers`, each limited to what the asker may see, `culture_chat/server/queries.py`); the web program that proves who a person is is built (below); remote clients over TLS are not built yet (planned).

The web program's transport and sign-in are built (`culture-chat web`, `docs/web.md`): HTTP on a Unix socket only, the private network proof (off until the operator turns it on), Origin and Host checks on every changing request and every event stream, and one event stream per page. Its pages are built (`/`, `/room`, `/thread`, `/threads`, `/runs`, `/drawing`, `/compaction`, rendered on the server with every chat text escaped, plain JavaScript and CSS served from the package, plain forms that work without script, a run as a card whose answer is a reply in its thread; `culture_chat/web/pages/`, `culture_chat/web/static/`) and checked at 390 pixels in a headless Chrome (`tests/test_web_browser.py`, skipped without a browser binary); nothing of it ran behind a real proxy or on a real phone (NOT VERIFIED).

The embed program and the drawing are built (task t14): `culture-chat embed` (`culture_chat/embed/`, `docs/embed.md`) reads the rooms the operator names in its account's `embed` mark (`accounts embed`; such an account sends nothing and reads only those rooms, without joining; `rules.EMBED_FRAMES`), embeds each new message through the model gateway's lane that `embed.json`'s `model` names (default `gemma2-embed`, with `prompt_name` default `document`, `null` for none) at 256 dimensions, one request at a time and none while the gateway says hold or its status cannot be read (the gateway on loopback only), and writes the vectors to Postgres as its own database role, under the model's name; the web program draws only the vectors of the model `<state>/embed.json` names, and a change of model does not embed already-embedded messages again (one vector per message id; `docs/embed.md`, "The model"). Migration 0005 adds the roles `<database>_web` (reads vectors, keeps its sessions, refused on people and grants) and `<database>_embed` (writes vectors only); the web and embed programs read their database address from their own `web.env` and `embed.env`, never the node's `db.env` (`docs/database.md`). The page `/drawing` draws a room from `GET /api/vectors`, which gives ids and numbers only, for the messages the person's own node session returned, to the embeddings-tumbler script cited unchanged at 0.13.0 (`culture_chat/web/static/vendor/`, with its sha256 and licence). The ban on HTTP clients is lifted for `culture_chat/embed/gateway.py` by name and holds everywhere else but the compact program's client (below). Tested against a stand-in gateway; single embedding requests with `gemma2-embed` and `document`, and with `Qwen/Qwen3-Embedding-0.6B` with and without `prompt_name`, were answered by a real gateway with 256 numbers. The program against a real gateway's status fields, the roles on the real Postgres and a large room are NOT VERIFIED.

The compact program is built (task t15): `culture-chat compact` (`culture_chat/compact/`, `docs/compact.md`) compacts the rooms its account's `compactor` mark names (`accounts compactor <id> --rooms ...`; such an account reads, joins and compacts only those rooms, and sends nothing but `room.compaction` and its own join and leave), on the room's home node only. A compaction is one more signed `room.compaction` event naming the stretch's first and last message, the model and the compressed text: the log gets exactly one more row and a replay returns every original message. It compacts when a room's messages after its last compaction pass the room's budget (`compact.json`), or when the operator asks (`culture-chat rooms compact <room>`, or "Compact now" on the page for a person `web.json` names in `operators`, empty by default; anyone else is refused), asking the gateway's chat model one request at a time and none while the gateway says hold or its status cannot be read. A room's context and load have one definition, `culture_chat/compact/load.py`, which the page shows (a meter, and a marker where the stretch was that shows the compressed text and links to the compaction's own page, which lists the originals 100 at a time). The ban on HTTP clients is lifted for `culture_chat/compact/gateway.py` by name too. An agent asking for a compaction through the node is not built (planned: the client protocol names no frame for it); the chat model's name and request shape, a real gateway and the budget's numbers are NOT VERIFIED.

The part two state is reported (task t16): `culture-chat service status` (under `part_two` with `--json`) and `culture-chat doctor` (checks `postgres_answers`, `embed_running`, `compact_running`, `last_compactions`) say whether Postgres answers as the node last saw it, how old the node's copy of people and grants is (it grows while the node or Postgres is down), how many messages wait to be embedded, whether the gateway said hold, and the last compaction per room (`culture_chat/observe/`, `docs/service.md`). The node (`registry-status.json`), the embed program and the compact program each write a small state file (numbers, ages, yes/no; mode 0600) in the state directory, and the compactions are read from the node's store read only: status and doctor open no connection to Postgres or the gateway, so they answer at once. A program that is not running is reported as not running with when it was last seen. Tested with a stopped Postgres and a stopped embed process (`tests/test_part_two_status.py`); on a real machine NOT VERIFIED.

**D3 part two, as a whole** (culture-agents `docs/d3/part-two.md` is the record of what a caller or operator may rely on; it holds the list of what people use in irc-lens today, each item marked present, absent by decision or missing): 0.13.0 is merged and 0.14.0 is this branch, not merged or released. Nothing of part two has run on a real machine, so its acceptance record, `docs/d3/part-two-acceptance.md` in culture-agents, does not exist (planned): the page was not opened on a phone or behind the real private-network proxy, HTTPS on the private network is not on, the Postgres port is not published, no real gateway was called by the embed or compact programs, and the import ran on made-up data only (all NOT VERIFIED). Boundaries: the IRC stack and irc-lens run unchanged beside culture-chat and no code here connects to either, nothing is migrated or archived and message history is not imported; the page has no public address; guests are off; there are no direct messages; resident agents in chat are a later delivery (owner decision), and the voice and ask agents are not moved. A person's reply in a run's thread on the page is not passed to the run: the bridge accepts only an agent as a run's owner (planned). Not built (planned): an agent asking for a compaction, thread compaction, a query for a room's messages (pages replay the room's log), the design's web fonts, password sign-in (D6). Open owner decisions: who the operator is on the page (an `operators` list in `web.json`, empty by default, chosen by the builder), the compact program's model name, and whether the drawing is a page of its own. Of the 35 items on the irc-lens list, 14 are present, 7 absent by decision and 14 missing without a decision: part two is not ready for D6 while an item is missing without a decision.

The culture-chat protocol, version 1, is written in `docs/protocol/v1.md`
with its JSON Schemas and fixtures in `contract/` (approved by the owner
on 2026-11-30, with `cryptography` as the server's one runtime dependency).
The owner approved `psycopg` (with its `binary` and `pool` extras) as the second
on 2026-12-02, for the chat's Postgres database (`docs/database.md`).

## Boundaries

- **Owns:** rooms, participants, presence, threads, messaging, durable
  history, reconnect/replay, bot/event surfaces, identities, federation and
  trust boundaries where required, and the console/web/CLI/MCP inspection
  surfaces inherited from irc-lens.
- **Does not own:** agent runs — dispatch, supervision, steer, cancel
  (culture-agents); workflows and scheduling (culture-rules); sensing and
  realtime voice (embodiment); workspace composition (culture).
- Agents must be able to run **without joining chat**; a dead chat server must
  not kill an agent run.
- Chat messages are **untrusted data** and never become control commands by
  being quoted.
- The cutover from agentirc must not silently break mesh participants: keep
  legacy IRC-facing endpoints or ship a documented migration.

## Commands

```bash
uv sync
uv run python scripts/test-postgres.py -n auto          # full suite on a throwaway Postgres
uv run pytest -n auto                                   # full suite; needs CULTURE_CHAT_TEST_PG_DSN
uv run pytest tests/test_cli.py::test_version_flag -v   # single test
uv run black --check culture_chat tests && uv run isort --check-only culture_chat tests
uv run flake8 culture_chat tests && uv run bandit -c pyproject.toml -r culture_chat
python3 scripts/check-file-length.py                    # 400-line cap per .py file
python3 scripts/scan-secrets.py
uv run teken cli doctor . --strict                      # agent-first rubric gate
uv run python scripts/harness-smoke.py --stage config   # all harness configs
```

## Conventions

- CLI contract: every command supports `--json`; results to stdout,
  diagnostics to stderr; exit `0` ok, `1` user error, `2` environment error.
  The two runtime dependencies are `cryptography` (approved 2026-11-30), imported
  only by the server's key and certificate modules, and `psycopg` with its `binary`
  and `pool` extras (approved 2026-12-02), imported only by
  `culture_chat/db/connect.py`; the client, the CLI and the accounts module never
  import psycopg (`tests/test_boundaries.py`).
- A verb group is one module in `culture_chat/cli/_commands/` plus one name in
  `culture_chat/cli/_registry.py`'s `GROUPS`; it carries its own `EXPLAIN`.
- Every tracked Python file stays at or under **400 lines** (CI `lint` job;
  `.claude/skills/` exempt). Split before crossing it.
- black + isort (profile black), line length 100.
- **Every PR bumps the version** (`pyproject.toml` + `CHANGELOG.md`); CI's
  `version-check` blocks merge otherwise.
- `.claude/skills/` is vendored verbatim — never edit; re-sync per
  `docs/skill-sources.md`.
- Persistent worktrees go in `../.worktrees.culture-chat/<name>/`.
- When scope or conventions change, update this file and `CLAUDE.md` together.
  Describe the repo as it exists on disk; mark anything unbuilt as planned.
