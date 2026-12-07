# AGENTS.override.md

This file is the **context layer** for the Pi harness (the `pi` CLI, and the
`associate` non-coding harness modelled on it) when it runs inside this repo.
Pi's context loader concatenates `AGENTS.md` or `CLAUDE.md` from its user-level
config directory, each parent directory, and the working directory — but an
`AGENTS.override.md` present in a directory replaces that directory's
`AGENTS.md`/`CLAUDE.md` entry outright rather than adding to it. So Pi reads
**this file instead of** the root `AGENTS.md` (the shared base colleague and
Qwen Code read) and instead of `CLAUDE.md` (the Claude Code guidance, which
assumes a coding session with repo-write authority Pi's lane does not have).

The identity and behavioral bounds for that lane — who Pi is here, what it may
and may not do — live in Pi's **system prompt** file,
[`.pi/SYSTEM.md`](.pi/SYSTEM.md), which replaces Pi's default coding-assistant
system prompt entirely. This file is project *context* only: what the repo is
and how it is laid out, not who is reading it.

## What this project is

`culture-chat` is the communication product of AgentCulture: the
human-and-agent chat surface for the mesh. It replaces `agentirc` (the custom
IRCd) and absorbs `irc-lens` (console, web UI, CLI/MCP inspection), per
[culture-agents#2](https://github.com/agentculture/culture-agents/issues/2).

It **owns** rooms, participants, presence, threads, messaging, history and
replay, bot/event surfaces and federation where required. It does **not** own
agent runs (culture-agents), workflows (culture-rules), or sensing and
realtime voice (embodiment). Agents must be able to run without joining chat.

**Today the repo holds** the scaffold from `culture-agent-template` plus the
first D3 pieces: the protocol (`docs/protocol/v1.md`), the store, the server
for one node with a local Python client, links between nodes, agent account
import, the run bridge and service units. D3 part one was accepted on 3 real
machines on 2026-12-01 (culture-agents `docs/d3/part-one-acceptance.md`), with
the stub harness for the counted checks. Still NOT VERIFIED: a real cut of the
network (only a link closed from one side was tested), restart after a reboot,
`service rollback` as a verb on a real machine (`service upgrade` was seen on one machine: it failed on a start race and rolled back cleanly, then succeeded with `--settle 10`; the bridge's wait for its node, added since, was seen once on one real machine at the first build of this change; of the fixes made since, the socket check was seen passing once on that machine (`service start` and an upgrade to the fixed build); its failing case, a stop during the wait and the retry rules are NOT VERIFIED on a real machine), the import of real
agentirc accounts, a person as a participant, a question asked by a real
harness, any real harness on aarch64, a run on the two aarch64 machines with
chat (no bridge is installed there), and more than 100 messages in a batch or
any throughput figure. The node's side of a person's session is built (client protocol 2 through an account with the web mark, decided from a copy of people and grants read from Postgres off the event loop, and the one grant the node writes itself, the creator's of a room an approved person or personal agent creates, also off it; with the four access rules applied on every delivery path and every send, and a grant's level (`read` sees a room and sends nothing into it, `write` is everything a grant allows; one rule, `access.Reach.send_ok`), a rule entry for every event type and frame, and the `run.notice` and `room.compaction` types in the contract (guests off; the personal-agent rule for mentions only); `docs/protocol/client-v2.md`); the run bridge tells a run's thread about replies with `run.notice`, each link's rewind points are kept on disk, and a node added to a room's scope later is given the room's history by a neighbour (design record Decisions 7 to 9; `docs/links.md`); the web program that proves who a person is is built (below); remote clients over TLS are planned, not present; if asked about them, say so.

The web program's transport and sign-in are built (`culture-chat web`, `docs/web.md`): HTTP on a Unix socket only, the private network proof (off until the operator turns it on), Origin and Host checks on every changing request and every event stream, and one event stream per page. Its pages are built (`/`, `/room`, `/thread`, `/threads`, `/runs`, `/drawing`, `/compaction`, rendered on the server with every chat text escaped, plain JavaScript and CSS served from the package, plain forms that work without script, a run as a card whose answer is a reply in its thread; `culture_chat/web/pages/`, `culture_chat/web/static/`) and checked at 390 pixels in a headless Chrome (`tests/test_web_browser.py`, skipped without a browser binary); nothing of it ran behind a real proxy or on a real phone (NOT VERIFIED).

The embed program and the drawing are built (task t14): `culture-chat embed` (`culture_chat/embed/`, `docs/embed.md`) reads the rooms the operator names in its account's `embed` mark (`accounts embed`; such an account sends nothing and reads only those rooms, without joining; `rules.EMBED_FRAMES`), embeds each new message through the model gateway's lane that `embed.json`'s `model` names (default `gemma2-embed`, with `prompt_name` default `document`, `null` for none) at 256 dimensions, one request at a time and none while the gateway says hold or its status cannot be read (the gateway on loopback only), and writes the vectors to Postgres as its own database role, under the model's name; the web program draws only the vectors of the model `<state>/embed.json` names, and a change of model does not embed already-embedded messages again (one vector per message id; `docs/embed.md`, "The model"). Migration 0005 adds the roles `<database>_web` (reads vectors, keeps its sessions, refused on people and grants) and `<database>_embed` (writes vectors only); the web and embed programs read their database address from their own `web.env` and `embed.env`, never the node's `db.env` (`docs/database.md`). The page `/drawing` draws a room from `GET /api/vectors`, which gives ids and numbers only, for the messages the person's own node session returned, to the embeddings-tumbler script cited unchanged at 0.13.0 (`culture_chat/web/static/vendor/`, with its sha256 and licence). The ban on HTTP clients is lifted for `culture_chat/embed/gateway.py` by name and holds everywhere else but the compact program's client (below). Tested against a stand-in gateway; single embedding requests with `gemma2-embed` and `document`, and with `Qwen/Qwen3-Embedding-0.6B` with and without `prompt_name`, were answered by a real gateway with 256 numbers. The program against a real gateway's status fields, the roles on the real Postgres and a large room are NOT VERIFIED.

The compact program is built (task t15): `culture-chat compact` (`culture_chat/compact/`, `docs/compact.md`) compacts the rooms its account's `compactor` mark names (`accounts compactor <id> --rooms ...`; such an account reads, joins and compacts only those rooms, and sends nothing but `room.compaction` and its own join and leave), on the room's home node only. A compaction is one more signed `room.compaction` event naming the stretch's first and last message, the model and the compressed text: the log gets exactly one more row and a replay returns every original message. It compacts when a room's messages after its last compaction pass the room's budget (`compact.json`), or when the operator asks (`culture-chat rooms compact <room>`, or "Compact now" on the page for a person `web.json` names in `operators`, empty by default; anyone else is refused), asking the gateway's chat model one request at a time and none while the gateway says hold or its status cannot be read. A room's context and load have one definition, `culture_chat/compact/load.py`, which the page shows (a meter, and a marker where the stretch was that shows the compressed text and links to the compaction's own page, which lists the originals 100 at a time). The ban on HTTP clients is lifted for `culture_chat/compact/gateway.py` by name too. An agent asking for a compaction through the node is not built (planned: the client protocol names no frame for it); the chat model's name and request shape, a real gateway and the budget's numbers are NOT VERIFIED.

The part two state is reported (task t16): `culture-chat service status` (under `part_two` with `--json`) and `culture-chat doctor` (checks `postgres_answers`, `embed_running`, `compact_running`, `last_compactions`) say whether Postgres answers as the node last saw it, how old the node's copy of people and grants is (it grows while the node or Postgres is down), how many messages wait to be embedded, whether the gateway said hold, and the last compaction per room (`culture_chat/observe/`, `docs/service.md`). The node (`registry-status.json`), the embed program and the compact program each write a small state file (numbers, ages, yes/no; mode 0600) in the state directory, and the compactions are read from the node's store read only: status and doctor open no connection to Postgres or the gateway, so they answer at once. A program that is not running is reported as not running with when it was last seen. Tested with a stopped Postgres and a stopped embed process (`tests/test_part_two_status.py`); on a real machine NOT VERIFIED.

**D3 part two, as a whole** (culture-agents `docs/d3/part-two.md` is the record of what a caller or operator may rely on; it holds the list of what people use in irc-lens today, each item marked present, absent by decision or missing): 0.13.0 is merged and 0.14.0 is this branch, not merged or released. Nothing of part two has run on a real machine, so its acceptance record, `docs/d3/part-two-acceptance.md` in culture-agents, does not exist (planned): the page was not opened on a phone or behind the real private-network proxy, HTTPS on the private network is not on, the Postgres port is not published, no real gateway was called by the embed or compact programs, and the import ran on made-up data only (all NOT VERIFIED). Boundaries: the IRC stack and irc-lens run unchanged beside culture-chat and no code here connects to either, nothing is migrated or archived and message history is not imported; the page has no public address; guests are off; there are no direct messages; resident agents in chat are a later delivery (owner decision), and the voice and ask agents are not moved. A person's reply in a run's thread on the page is not passed to the run: the bridge accepts only an agent as a run's owner (planned). Not built (planned): an agent asking for a compaction, thread compaction, a query for a room's messages (pages replay the room's log), the design's web fonts, password sign-in (D6). Open owner decisions: who the operator is on the page (an `operators` list in `web.json`, empty by default, chosen by the builder), the compact program's model name, and whether the drawing is a page of its own. Of the 35 items on the irc-lens list, 14 are present, 7 absent by decision and 14 missing without a decision: part two is not ready for D6 while an item is missing without a decision.

## Prompt files by harness

- **Claude Code** reads [`CLAUDE.md`](CLAUDE.md) — the fullest write-up.
- **colleague** reads [`AGENTS.md`](AGENTS.md) then
  [`AGENTS.colleague.md`](AGENTS.colleague.md).
- **Qwen Code** reads [`QWEN.md`](QWEN.md) plus `AGENTS.md`.
- **Pi / associate** reads this file plus `.pi/SYSTEM.md`.

## Identity

`culture.yaml` declares `suffix: culture-chat`, `backend: claude`, so
`CLAUDE.md` is the live mesh-resident prompt. A Pi session here is a **local
tool session**, not the mesh resident; running `pi` neither requires nor
changes that declaration.

## Layout (what you can read/find/summarize here)

```text
culture_chat/             agent-first CLI (cited from teken's python-cli reference)
  cli/                    parser, error/output contract, _commands/ (verbs)
  explain/                markdown catalog for `explain`
tests/                    pytest suite
scripts/                  harness-smoke (+ _harness_smoke/), check-file-length, scan-secrets
docs/                     harness selection/automation contract, skill provenance
.claude/skills/           vendored guildmaster skill kit (cite-don't-import)
culture.yaml              mesh identity (suffix + backend) and `gate` commands
.github/workflows/        tests + deploy (PyPI Trusted Publishing)
```

## Conventions worth knowing before you answer a question about this repo

- The vendored skills under `.claude/skills/` are cited **verbatim** — never
  propose editing their scripts; the fix belongs upstream
  (`docs/skill-sources.md`).
- Every tracked Python file stays at or under 400 lines
  (`scripts/check-file-length.py`, run in CI).
- Every PR bumps the version (`version-bump` skill); CI's `version-check` job
  blocks merge otherwise.
- This file describes the repo **as it exists on disk today**.
