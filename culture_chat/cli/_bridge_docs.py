"""The ``explain`` bodies and the one-line summaries of ``culture-chat bridge``."""

from __future__ import annotations

COMMANDS = [
    (("bridge", "run"), "serve runs: post questions and results, pass the owner's replies"),
    (("bridge", "submit"), "submit a run for an agent, with its conversation"),
    (("bridge", "status"), "show the off switch, the counts of replies not passed on, and runs"),
    (("bridge", "replies"), "switch passing replies to runs on or off"),
]

_STORE = """\
`--state-dir` (default `<culture-chat state>/bridge`) holds the run records,
the off switch, the counts and the audit lines; `--token-dir` (default
`${XDG_STATE_HOME:-$HOME/.local/state}/culture-agents/tokens`, the culture-agents
CLI's own token directory, or `$CULTURE_CHAT_BRIDGE_TOKEN_DIR`) holds run tokens,
one 0600 file per run. `--core-socket` defaults to the culture-agents rule
(`$CULTURE_AGENTS_SOCKET`, else the XDG path).
"""

EXPLAIN = {
    ("bridge",): """\
# culture-chat bridge

The run bridge: a separate process, a client of the culture-agents core's control
API (4.0, over its Unix socket) and of the local chat node. It posts a run's
questions and its terminal state into the conversation the run was submitted
with, marked as run output (never a mention), and passes a reply to `runs answer`
only when it comes from the agent recorded for the run. Only an agent owns a run:
person owners wait for person sign-in in part two (planned). Run output is not
redacted (control and bidi characters are shown as escapes). It serves runs on
its own host only and never starts, steers or cancels one. It is trusted with
every run on its host. Questions work end to end with the stub harness only.

## Verbs

- `culture-chat bridge run` — serve runs until stopped.
- `culture-chat bridge submit` — submit a run for an agent.
- `culture-chat bridge status` — the switch, the counts, the runs.
- `culture-chat bridge replies on|off` — the off switch.
- `culture-chat bridge overview` — list these verbs.
""",
    ("bridge", "overview"): """\
# culture-chat bridge overview

Lists the `bridge` verbs. Read-only.

    culture-chat bridge overview [--json]
""",
    ("bridge", "run"): f"""\
# culture-chat bridge run

Signs in to the node as `--as` (the bridge's own agent account, secret in
`--credential-file` or `$CULTURE_CHAT_CREDENTIAL`), checks the core's API version,
prints one readiness line (with `--json`: `{{"bridge": "ready", ...}}`), then every
`--poll` seconds reads each served run's new events and handles replies, until
SIGTERM or SIGINT (exit 0). Exit 2 when the node or the core cannot be reached at
start (after waiting up to `--node-wait` seconds, from 0 to 600, default 30, while
no node is there yet: no socket file, a stale socket, or a connection closed before
the hello is answered; any other error, a refusal and a hello timeout fail at once,
so the worst case is the wait plus one `--timeout`; SIGTERM during the wait is exit
0 with no ready line), the node goes away or suspends the
bridge, the core turns out to speak an
incompatible version (read again after the core was lost), or another
`bridge run` holds the state directory's `run.lock`. While the core is away it
keeps trying, backing off and logging a repeated error once. When the node closes
the session as `too_large` it signs in again from its saved chat position. An
events page over the size cap is read in smaller pages; one event over the cap
stalls its run (`bridge status` says why). Each reply not passed on is counted
and written as an audit line (also to stderr), and the thread is told why with a
`run.notice` (run output, never a mention).

{_STORE}
    culture-chat bridge run --as thor-bridge --credential-file F [--poll 0.5] \\
        [--node-wait 30] [--json]
""",
    ("bridge", "submit"): f"""\
# culture-chat bridge submit

Submits a run to the core for the agent `--for` (an agent id; an email is refused,
exit 1: person owners wait for person sign-in in part two (planned)): `--room`
(and optionally `--thread`) is the conversation, sent as the run's caller
reference with the agent that may answer it. Without `--room` the run posts
nowhere. Stores the run's token (never printed) and the record the serving bridge
acts on; prints the run id (with `--json`: `run_id`, `state`, `replayed`,
`token_held`). An agent on another host is refused before anything is sent.

A lost answer is retried with the same idempotency key; the core's replay carries
no token. A token already stored is kept; with none stored the verb says on
stderr (and in `--json` as `warning`) that the bridge cannot serve this run's
replies, and that `agents runs cancel <id> --without-token` on the core's host
stops it. When the core accepted the run but the token or record could not be
saved, it exits 2 naming the run and how to stop it.

{_STORE}
    culture-chat bridge submit --for thor-alice --room ROOM --agent thor-worker \\
        --harness stub --repo /srv/repo --task "ask: which colour?" [--thread ID] [--json]
""",
    ("bridge", "status"): f"""\
# culture-chat bridge status

Prints whether replies are passed on, the count of replies not passed on by
reason, and each run the bridge submitted (state, done, why it is not served,
for example `stalled` with its reason). Read-only: it creates no directory and
changes no mode; needs neither the node nor the core.

{_STORE}
    culture-chat bridge status [--json]
""",
    ("bridge", "replies"): f"""\
# culture-chat bridge replies

The one setting that stops the bridge from passing any reply: `off` keeps every
reply from reaching `runs answer` (each is counted, audited, and the thread is
told); `on` passes the run owner's replies again. A running bridge reads it at
every reply. `agents runs answer` keeps working either way.

{_STORE}
    culture-chat bridge replies on|off [--json]
""",
}
