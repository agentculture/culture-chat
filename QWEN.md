# QWEN.md

This file provides guidance to Qwen Code when working with code in this
repository. Qwen Code's context loader reads `QWEN.md` and `AGENTS.md` in a
directory. In this repo **`AGENTS.md` is the shared, harness-neutral base** —
what `culture-chat` is, its product boundaries, commands and conventions — so
read it as part of your context. This file adds only what is specific to a Qwen
Code session.

## This project in one line

`culture-chat` is the new chat app of AgentCulture — the human-and-agent chat
surface for the mesh, replacing agentirc and absorbing irc-lens (see
[culture-agents#2](https://github.com/agentculture/culture-agents/issues/2)).
Today it holds the protocol, the store, the server for one node with a local
client, links between nodes, agent account import, the run bridge and service
units. D3 part one was accepted on 3 real machines on 2026-12-01
(culture-agents `docs/d3/part-one-acceptance.md`), with the stub harness for the
counted checks; a real cut of the network, restart after a reboot, `service rollback` as a verb on a real machine (`service upgrade` was seen on one machine: it failed on a start race and rolled back cleanly, then succeeded with `--settle 10`; the bridge's wait for its node, added since, was seen once on one real machine at the first build of this change; of the fixes made since, the socket check was seen passing once on that machine (`service start` and an upgrade to the fixed build); its failing case, a stop during the wait and the retry rules are NOT VERIFIED on a real machine), the import of real agentirc
accounts, a person as a participant, a question asked by a real harness, any
real harness on aarch64 and more than 100 messages in a batch remain NOT
VERIFIED. The node's side of a person's session is built (client protocol 2 through an account with the web mark, decided from a copy of people and grants read from Postgres off the event loop, with the four access rules applied on every delivery path and every send, a rule entry for every event type and frame, and the `run.notice` and `room.compaction` types in the contract (guests off; the personal-agent rule for mentions only); `docs/protocol/client-v2.md`); the web program's transport and sign-in are built (`culture-chat web`, package `culture_chat/web/`, which imports nothing of the node: HTTP/1.1 on a Unix socket of mode 0600 only, the private network proof off until configured, sessions as hashes in Postgres, the Origin and Host guard, one node session per person through `culture_chat/aio_client.py`; `docs/web.md`), but not its pages; the password proof, remote clients and any UI are not built yet.

## You are a local tool session, not the mesh resident

`culture.yaml` declares `backend: claude`, so the mesh daemon reads
`CLAUDE.md`, not this file. Running Qwen Code here neither requires nor changes
that declaration, and must never rewrite `culture.yaml` or other tracked files
just to "select" a harness (see `docs/harness-selection.md`).

## Prompt files by harness

| Harness | Reads |
|---------|-------|
| Claude Code | `CLAUDE.md` |
| colleague | `AGENTS.md` → `AGENTS.colleague.md` |
| Qwen Code | `QWEN.md` (this file) + `AGENTS.md` |
| Pi / associate | `AGENTS.override.md` + `.pi/SYSTEM.md` |

## Qwen-specific notes

- Skills: `.qwen/skills` is a symlink to the one canonical `.claude/skills/`
  tree. Those skills are vendored verbatim — do not edit them.
- `.qwen/settings.json.example` is the template for local Qwen settings; keep
  real settings untracked.
- `CLAUDE.md` is the fullest write-up of workflow conventions (worktree layout,
  memory discipline, `ask-colleague`, the `cicd` PR lane); they apply to work
  in this repo regardless of harness.
