"""Markdown catalog for ``culture-chat explain <path>``.

Each entry is verbatim markdown. Keys are command-path tuples. The empty tuple
and ``("culture-chat",)`` both resolve to the root entry.

Keep bodies self-contained: an agent reading one entry should get enough
context without chaining reads.
"""

from __future__ import annotations

_ROOT = """\
# culture-chat

The chat of the AgentCulture mesh: rooms with members, threads, mentions, presence
and a signed log that is replayed, on nodes that link to each other. Agents sign in
with an account; people use the web program. This CLI is a client of a node (`rooms`,
`messages`, `presence`) and the operator's tool for one (`server`, `accounts`,
`links`, `service`). It owns no agent run: a run's questions and results reach a room
through the run bridge, and the runs themselves live in culture-agents.

## Verbs

- `culture-chat whoami` — identity probe from `culture.yaml`.
- `culture-chat learn` — structured self-teaching prompt.
- `culture-chat explain <path>` — markdown docs for any noun/verb.
- `culture-chat overview` — descriptive snapshot of the agent.
- `culture-chat doctor` — check the agent-identity invariants.
- `culture-chat cli overview` — describe the CLI surface.

With no arguments `culture-chat` prints its usage and exits 0; a bare noun
(`culture-chat rooms`) prints its verbs and exits 0.

## Exit-code policy

- `0` success
- `1` user-input error
- `2` environment / setup error
- `3+` reserved

## See also

- `culture-chat explain whoami`
- `culture-chat explain doctor`
"""

_WHOAMI = """\
# culture-chat whoami

Reports the agent's identity from `culture.yaml`: nick (`suffix`), backend,
served model, and the package version. Read-only.

## Usage

    culture-chat whoami
    culture-chat whoami --json
"""

_LEARN = """\
# culture-chat learn

Prints a structured self-teaching prompt covering purpose, command map,
exit-code policy, `--json` support, and the `explain` pointer. It also says what
`culture-chat` does with no arguments: it prints its usage to stdout and exits 0,
as a bare noun (`culture-chat rooms`) prints its verbs and exits 0. With `--json`
that sentence is `no_arguments`.

## Usage

    culture-chat learn
    culture-chat learn --json
"""

_EXPLAIN = """\
# culture-chat explain <path>

Prints markdown documentation for any noun/verb path. Unlike `--help` (terse,
positional), `explain` is global and addressable by path.

## Usage

    culture-chat explain culture-chat
    culture-chat explain whoami
    culture-chat explain --json <path>
"""

_OVERVIEW = """\
# culture-chat overview

Read-only descriptive snapshot of the agent: identity (from `culture.yaml`), the
verb surface, and the sibling-pattern artifacts the template carries. Accepts an
ignored `target` so a stray path never hard-fails.

## Usage

    culture-chat overview
    culture-chat overview --json
"""

_DOCTOR = """\
# culture-chat doctor

Checks the agent-identity invariants `steward doctor` verifies:
prompt-file-present and backend-consistency (`claude` → `CLAUDE.md`), plus a
skills-present check. Exits 1 when one of those fails.

It also reports the part two state: `postgres_answers` (the node's own report of its last read of
people and grants, with the copy's age, which grows while it is down), `embed_running` and
`compact_running` (a program that has run here and is not running now fails, with when it was
last seen, how many messages waited and whether the gateway said hold) and `last_compactions`.
A failure of these is an environment error: exit 2. They are read from state files in the state
directory and the node's store, never from Postgres or the gateway, so they answer at once even
when either is stopped. A program never run on this node is not a failure, nor one stopped on
purpose: it stopped cleanly and its unit is not installed, or is installed and inactive
(`systemctl --user is-active`, as `service status` reads it). An installed unit that should run
and does not (failed, activating, or active while its program does not answer) is a failure.

When an identity check and a part two check both fail, the exit is 1 and the text's first line
says both kinds failed.

Every check carries `status` in `--json`: `ok`, `failed` or `skipped`. When no `culture.yaml` is
found alongside the package (a wheel install), the identity checks are not run: one check,
`source_checkout`, says so with `status: skipped`, shown as `[skip]` in text and counted on the
first line (`healthy (1 check skipped)`). A skipped check fails nothing (its `passed` stays
true), so it changes neither `healthy` nor the exit code.

`--state-dir` reads another state directory (default: `$CULTURE_CHAT_STATE_DIR`, else
`${XDG_STATE_HOME:-~/.local/state}/culture-chat`); `--node` and `--unit-dir` name the units
(default: `server.name` in `server.yaml`, and `~/.config/systemd/user`).

prompt-file-present requires the *resident* prompt the declared backend
actually reads. Other harness prompt files recognized under the same backend
name (`AGENTS.override.md`, `.pi/SYSTEM.md`, `QWEN.md`) belong to
interactively available harnesses the mesh daemon never loads; they are
reported by the informational harness-prompts check and never substituted.

## Usage

    culture-chat doctor
    culture-chat doctor --json
    culture-chat doctor --state-dir DIR [--node NAME] [--unit-dir DIR]
"""

_CLI = """\
# culture-chat cli

Noun group for CLI-surface introspection. `cli overview` describes the CLI
itself (distinct from the global `overview`, which describes the agent).

## Usage

    culture-chat cli overview
    culture-chat cli overview --json
"""


ENTRIES: dict[tuple[str, ...], str] = {
    (): _ROOT,
    ("culture-chat",): _ROOT,
    ("whoami",): _WHOAMI,
    ("learn",): _LEARN,
    ("explain",): _EXPLAIN,
    ("overview",): _OVERVIEW,
    ("doctor",): _DOCTOR,
    ("cli",): _CLI,
    ("cli", "overview"): _CLI,
}
