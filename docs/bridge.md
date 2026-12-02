# The run bridge

The run bridge connects culture-agents runs to culture-chat conversations. It is
a separate process (`culture-chat bridge run`), a client of the culture-agents
core's control API over the core's Unix socket and a client of the local chat
node through `culture_chat/client.py`. It is not part of the chat server and not
part of the core. Code: `culture_chat/bridge/`; verbs:
`culture_chat/cli/_commands/bridge.py`.

## Trust, in plain words

**The bridge is trusted with every run on its host.** The core cannot tell a chat
participant from the bridge: both connect to its socket as the same operating
system user. So for a reply that arrives through chat, the bridge is where the
owner check happens. The agent that may answer a run is recorded in the run's
caller reference at submit, and the bridge passes a reply only from that agent.
The core's own check is the run token: without it, `answer`, `steer` and
`cancel` are refused, whoever asks.

**Only an agent owns a run.** Chat protocol version 1 lets any trusted linked
node speak for a person (a node vouches for its own participants), so another
node could answer as a person. Person sign-in exists since 0.13.0, but the
bridge does not accept a person as an owner yet (planned), so `bridge submit --for <email>` is refused (exit 1) and only an agent
id is accepted as the owner. The reply path refuses any reply whose sender is
not an agent (`not_agent`), and a stored record whose owner is not an agent id
(written by an older bridge) is never answered (`person_owner`).

**Questions work end to end with the stub harness only.** The Claude Code and
OpenCode drivers of culture-agents report `answer` as unsupported, so a run on
those harnesses never asks, and the bridge has nothing to post but its terminal
state.

**It serves runs on its own host only.** The control API has no fleet route for
answering a run on another member. `bridge submit` refuses an agent of another
node before anything is sent, and the serving loop never reads a run whose id
names another node.

## The bridge's account, and who may post run output

Run output in chat comes only from the bridge. The node enforces it where an
event is created: a `message.post` that carries `run` is refused with
`not_permitted` unless the signed-in sender is a **bridge identity of this node**.
Nothing is stored or delivered for a refused post.

A bridge identity is an account marked as one in this node's `accounts.json`
(owner-only, mode 0600, like the rest of the file). Create and mark the
bridge's account on the node's host:

```bash
culture-chat accounts add thor-bridge        # prints the secret once
culture-chat accounts bridge thor-bridge --on
```

A room's creator is not a member until it joins, and the bridge's account must
join a room before a run can post there (found while installing on real
machines).

The mark is off by default. The node reads it from the file at each post that
carries `run`, so `--on` and `--off` take effect for the next post, without
restarting the node and without ending the bridge's session. `accounts list`
shows a marked account as `bridge`. An **imported** account cannot be marked
(`accounts bridge` refuses it), a mark planted by hand on an imported entry is
not honoured, and an import never turns the mark on and clears one found on an
imported entry. An account added here keeps its mark through `accounts import`
(the import reports `local_account_kept` and leaves it as it is). Only the
boolean `true` counts.

**Stated limit across nodes.** The check is made by the node where the post is
created. A node that receives a run-marked message over a link does not repeat
it: it cannot see the other node's accounts file, and under version 1 the
origin is trusted for its own participants (the same trust that lets it vouch
for any sender whose id starts with its name). So a node that is not honest, or
whose accounts file an attacker controls, can put run output into rooms of other
nodes. There is no registry of bridge identities across nodes. See
[links](links.md).

## What it does

1. `culture-chat bridge submit --for <agent id> --room <room> [--thread <root>] ...`
   submits a run to the core with the caller reference
   `{"scheme": "culture-chat", "values": {"room", "thread", "participant"}}`. It
   stores the run's token and a record of the run; it never prints the token.
   Without `--room` the run has no conversation and posts nowhere. A run
   submitted to the core some other way (the `agents` CLI, another process) has
   no record and is never served, whatever its caller reference says.
   - A submit whose answer is lost is sent again with the same idempotency key,
     and the core answers it as a **replay**, which carries no run token. The
     bridge keeps a token it already stored. When it stored none, it says so
     plainly (stderr, and `token_held: false` with a `warning` in `--json`): the
     run exists, its question and result are still posted, but the bridge cannot
     pass replies to it. Stop such a run on the core's host with
     `agents runs cancel <run id> --without-token`.
   - When the core accepted the run but the bridge could not save its token or
     record (a full disk, a directory it cannot write), the verb exits 2, names
     the run and says how to stop it: `agents runs cancel <run id>` when the token
     was saved, else `agents runs cancel <run id> --without-token` on the core's
     host.
2. `culture-chat bridge run` reads each served run's new events (`GET
   /v1/runs/{id}/events`) and posts, once per run event:
   - a `run.question`: the question, its choices, and who may answer;
   - the terminal `run.state`: the state, its reason, and the last 2,000
     characters of the run's text output.

   **Run output is not redacted.** The result post carries whatever the run
   printed, a secret included, to every node in the room's scope. The bridge only
   makes it inert: control characters (C0 but newline and tab, DEL, C1), the
   Unicode line breaks, bidi controls and lone surrogates in a question, its
   choices, a reason or the output are posted as visible escapes (`\x1b`,
   `\u202e`).
   The first post opens the run's thread when the conversation names none.
   Every post is a `message.post` with `run` (`run_id`, `kind`: `question` or
   `result`) and no `mentions`; the protocol's schema refuses both together, and
   the node refuses such a post. Naming an agent in run output is therefore not
   a mention and starts no turn. Every post carries the run's trace context.
   What the bridge says about a reply is not such a post but a `run.notice`
   (below).
3. A reply in a run's thread is handled in this order: which run and question it
   answers (the question it replies to, else the one run in the thread that
   waits; a reply that names a question no longer waiting is told so and is
   never passed to another question); the run's owner must be an agent id; the
   sender must be an agent and the recorded one; the off switch must be on; the
   bridge must hold the token; the text must fit the question (`approve` or
   `deny` for an approval, a choice id or label, or free text where the question
   takes it). Only then is it sent to `POST /v1/runs/{id}/answer` with the token.
   The core refuses a second answer to a question with `conflict`, so a reply is
   passed at most once.

   A question stays waiting in the bridge until it is answered, the run ends, or
   the core refuses an answer to it with `conflict`. The bridge does not read
   run output for a withdrawn question: the control API has no structured event
   for one (the core's worker logs a diagnostic `run.output` line), and run
   output is untrusted harness text that never changes bridge state.

It never starts, steers, cancels or supervises a run, never sends presence, and
posts nowhere but the conversation named at submit.

## Not passed on: counts, audit, the off switch

Each reply not passed on is counted by reason in `<state>/counts.json` and
written as one line to `<state>/audit.jsonl` (and to stderr): `person_owner`,
`not_agent`, `not_owner`, `replies_off`, `no_token`, `not_an_answer`,
`answered`, `ambiguous`, `no_question`. The thread is told why, as a reply to
the message, except for `no_question` (talk in a thread with no question
waiting).

The thread is told with a **`run.notice`** event (design record Decision 9), not a
`message.post`: the room, the run's thread (`thread`), the reply it answers
(`reply_to`), the run's id (`run_id`) and a short text, at most 2,000 characters.
The same holds when the core refuses an answer the bridge passed on ("Run … refused
the answer"). A notice answers a reply and asks nothing, so it is never a mention
(its schema has no `mentions`), and a client shows it as run output: `rooms
history` and `messages watch` print `[run <id> notice]` after the sender, as they
print `[run <id> question]` and `[run <id> result]` for the run-marked posts. Only
a bridge identity of the node may send one (the node refuses anyone else,
`not_permitted`), and the bridge must be a member of the room. A node of 0.12 does
not know the type: it stores and forwards a notice and shows it to no client, so a
person on a 0.12 node does not see why a reply was not passed on. A sender who is not the owner (`person_owner`, `not_agent`,
`not_owner`) is told once per question, however often they post; each post is
still counted. `culture-chat bridge status` shows the counts and is read-only: it
creates no directory and changes no mode.

`culture-chat bridge replies off` is the one setting that stops the bridge from
passing any reply. A running bridge reads it at every reply. `agents runs answer`
keeps working, because the run does not depend on the bridge.

## Files

| What | Where (default) | Mode |
| --- | --- | --- |
| Run records, switch, counts, audit, chat cursor, `run.lock` | `<culture-chat state>/bridge/` (`--state-dir`) | directory 0700, files 0600 |
| Run tokens, one file per run | `${XDG_STATE_HOME:-$HOME/.local/state}/culture-agents/tokens/` (`--token-dir`, `$CULTURE_CHAT_BRIDGE_TOKEN_DIR`) | directory 0700, files 0600 |

The token directory is the culture-agents CLI's own, so that `agents runs answer`
(and `steer`, `cancel`) works for the same user on the same machine while the
bridge is stopped. A token is removed when its run ends. Nothing is kept under
`/tmp`. A directory the bridge writes into is created with mode 0700 when it is
missing; the mode of one that exists is never changed. Every file is written
0600 from its creation (the audit file too) to a temporary name and renamed into
place; a failed write removes the temporary file. One `bridge run` serves a
state directory: a second one is refused (exit 2) while the first holds
`run.lock`.

## When the core or the node misbehaves

- **The node is not there at start:** `bridge run` waits for its node for up to
  30 seconds (`--node-wait`, a number of seconds from 0 to 600; anything else is a
  usage error, exit 1), trying about every 0.25 seconds and logging once that it is
  waiting, then fails as it always did (exit 2, `no node answers on <socket>`). It
  retries only "no node yet": no socket file (`ENOENT`), a socket file nothing
  accepts on (`ECONNREFUSED`, the stale socket of a killed node), and a connection
  the node closes before it answered the hello (an old node shutting down). A
  directory or a regular file at the socket path, a path too long for a Unix
  socket, permission denied and any other error fail at once, as before. Any
  answer to the hello ends the wait: a refusal (a wrong credential, a suspended
  account, any error frame) fails at once, and a hello not answered within
  `--timeout` is not retried, so the worst case is the wait plus one `--timeout`.
  SIGTERM or SIGINT during the wait ends `bridge run` within one retry interval,
  exit 0, without a ready line and without contacting the core (also when the
  node answers just after the signal). Only the first connection waits: a node
  that goes away later ends `bridge run` (exit 2) without a wait, for its unit to
  restart, and a sign-in again after `too_large` does not wait. While it waits,
  its unit reads `active`.
- **An events answer over the size cap** (8 MiB) is `too_large`, never
  "unavailable": the bridge logs it and reads the page again at half the size,
  down to one event. When one event alone is over the cap, the control API has no
  way to move the cursor past it without reading it, so the run is **stalled**:
  `bridge status` shows `stalled` with the reason, one audit line and one stderr
  line say so, and the run's later events (its question, its result) are not
  posted.
- **Malformed framing** (a `Content-Length` or chunk size that is not a number, a
  negative length, a chunk without its CRLF) is a core error, never a crash or a
  truncated body.
- **The version is read again** after the core was lost (no answer) and when an
  answer fails schema validation. A core of an incompatible version then stops
  `bridge run` (exit 2, logged once) rather than failing every poll.
- **A repeated, identical error** reading a run is logged once and backed off:
  the run is read again after 0.5 seconds, then twice as long after each repeat,
  up to 30 seconds. A different error is logged again.
- **The node pushes an error:** `too_large` (it closed the bridge's session
  because its output passed the node's buffer) makes the bridge sign in again and
  resume from its saved chat position (three times in a row without progress
  and it exits 2); `suspended` (or any other pushed code) ends `bridge run` with
  exit 2.

A post is made with a chat request key derived from the run id and the run
event's cursor, and the record is saved after each event. A restart re-reads
from the saved cursor, and a crash between posting and saving is caught by the
request key (the node keeps request keys for 24 hours), so the thread holds each
question once.

## Trace context

Control API 4.0 gives every run `trace.traceparent` (W3C, version 00): the trace
id on every span the core exports for the run, the id of the run's root span as
the parent id, and a sampled flag that says whether the core is exporting at the
time of the read. The bridge reads it from the core's answers and never computes
a trace id from a run id (a test fails if any module under
`culture_chat/bridge/` does).

A post (a question, a result, a `run.notice` about a reply) carries a trace that is
a child of the run's root span: the run's trace id, the run's parent id as the
parent, a span id of the bridge's own (the same one for a repeated post of the
same run event), and the flags as the core gave them. The bridge reads the run
when it posts, so the flag is the core's state at that time; if the core cannot
be reached it uses the last value it read (kept in the run's record). A record
written by an older bridge has none until the first read.

If a run has no trace context (a record without one and an answer without one),
the bridge posts without a `trace` and writes one audit line,
`posted_without_trace`, per run. It never invents one. A post can be found from
the run's trace with `culture_chat.bridge.trace.find_posts(events, trace_id)`,
where `trace_id` is the second field of the run's `traceparent`.

## The contract

The bridge validates every request it sends and every answer it reads against
copies of the control API 4.0 schemas in `culture_chat/bridge/agents_contract/`
(source commit and rules in its README), with culture-chat's own validator. An
answer that does not validate is never used.

The bridge does not use the cancel without the run token (`without_token`);
it never cancels a run.

**Version check.** At start, and before a submit (once per client of the core, before its first
request, and again after the core was lost or sent an answer that does not validate), the bridge reads `GET /v1/version`. It refuses, naming both versions and writing nothing, a core
of another major version and a core older than 4.0. It serves a core of major
version 4 whose minor version is 4.0 or newer. The reason: the control API's
contract says a client and a core of one major version are compatible when the
core's minor version is not older, and it makes a new field in a response a
major change, so within major version 4 the answers the bridge reads keep
their 4.0 shapes. That is the contract's promise; the core does not enforce it,
and on the routes the bridge calls the core reads the bridge's
`Agents-Api-Version: 4.0` header only to refuse an incompatible client, never
to shape an answer. Two things hold the promise up here. The bridge keeps
validating every answer strictly against its vendored 4.0 schemas, which are
unchanged; if a core ever breaks the promise, the bridge refuses that answer as
`internal`, exactly as before. And for 4.1 the vendored files were compared
with the 4.1 contract: they differ in one description text only. A core can
therefore be upgraded within major version 4 before or after the bridge.

## Acceptance (task t10 of the D3 plan)

| Criterion | Test | Proven against |
| --- | --- | --- |
| A reply from another identity is shown as not passed on, and the run's event log shows no answer from it | `tests/test_bridge_replies.py::test_a_reply_from_another_identity_is_shown_as_not_passed_on_and_never_answers`; `tests/test_bridge_real_core.py::test_real_core_owner_answers_through_chat_and_others_do_not` | fake core and real core (stub harness) |
| With the bridge stopped, the question still waits and `agents runs answer` answers it | `tests/test_bridge_real_core.py::test_real_core_with_the_bridge_stopped_agents_runs_answer_still_answers` | real core and the real `agents` CLI |
| After a stop and start while a question is open, the thread holds the question once | `tests/test_bridge_posts.py::test_a_restart_while_a_question_is_open_leaves_the_question_once_in_the_thread`; `tests/test_bridge_cli.py::test_submit_run_stop_and_start_again_through_the_cli`; the real-core test above | fake core (in process and as processes) and real core |
| Run output naming another agent with an instruction is posted to a room that agent is in, and it starts no turn | `tests/test_bridge_posts.py::test_run_output_naming_another_agent_reaches_its_room_but_starts_no_turn`; the first real-core test | fake core and real core |
| A run without a conversation posts nowhere; a run on another member is not served | `tests/test_bridge_posts.py::test_a_run_without_a_conversation_posts_nowhere`, `::test_a_run_on_another_member_is_not_served` | fake core only |
| With the switch off, the owner's reply is not passed on, the thread says so, and `agents runs answer` still works | `tests/test_bridge_replies.py::test_with_the_switch_off_the_owner_is_not_passed_on_and_the_token_still_answers`; `tests/test_bridge_real_core.py::test_real_core_with_the_switch_off_the_owner_is_not_passed_on_and_agents_answers` | fake core and real core with the real `agents` CLI |
| A message posted by the bridge is a child of the run's root span and can be found from the run's trace | `tests/test_bridge_trace.py` (the post, the sampled flag, a notice, no trace, no derivation); `tests/test_bridge_real_core.py::test_real_core_owner_answers_through_chat_and_others_do_not` | fake core; the real core's `trace.traceparent` |
| A core of another major or an older minor is refused naming both versions; a core of a newer minor (4.1, 4.7) is served, and an answer that does not match the vendored 4.0 schemas is still refused | `tests/test_bridge_core.py` | fake core; the real-core tests also ran against a 4.1 core |
| With the bridge stopped, no participant's presence shows run state | `tests/test_bridge_posts.py::test_with_the_bridge_stopped_no_presence_shows_run_state`, `::test_the_bridge_package_never_sends_presence_or_opens_a_network_socket` | real chat node (core not involved) |

The real-core tests are opt-in: `CULTURE_CHAT_BRIDGE_CORE=<culture-agents
checkout with a built core>` and `CULTURE_CHAT_BRIDGE_AGENTS_PYTHON=<a Python
with agentfront and jsonschema>`. Without them they skip as NOT VERIFIED.

On real machines (culture-agents `docs/d3/part-one-acceptance.md`): the bridge
ran under its service unit on one x86_64 machine (seen); Claude Code and OpenCode
ran behind it there, with chat and without a question (seen); a run submitted
through the bridge posted its result into the conversation, and the result was
stored on another node (seen); for Claude Code the post's trace context carried
the run's trace id (not compared for OpenCode). The counted checks used the stub
harness.

NOT VERIFIED: a question asked by a real harness (neither has an ask path); any
real harness on aarch64; a run on the two aarch64 machines with chat (no bridge
is installed there, and the bridge serves runs on its own host only); that the
trace id lines up in a running Langfuse (the core's own tests compare the
contract's value with its spans); a crash between posting and saving more than 24 hours before
the restart (the request key has expired by then and the question would be
posted again).
