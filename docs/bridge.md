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
owner check happens. The chat identity that may answer a run is recorded in the
run's caller reference at submit, and the bridge passes a reply only from that
identity. The core's own check is the run token: without it, `answer`, `steer`
and `cancel` are refused, whoever asks.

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

1. `culture-chat bridge submit --for <identity> --room <room> [--thread <root>] ...`
   submits a run to the core with the caller reference
   `{"scheme": "culture-chat", "values": {"room", "thread", "participant"}}`. It
   stores the run's token and a record of the run; it never prints the token.
   Without `--room` the run has no conversation and posts nowhere. A run
   submitted to the core some other way (the `agents` CLI, another process) has
   no record and is never served, whatever its caller reference says.
2. `culture-chat bridge run` reads each served run's new events (`GET
   /v1/runs/{id}/events`) and posts, once per run event:
   - a `run.question`: the question, its choices, and who may answer;
   - the terminal `run.state`: the state, its reason, and the last 2,000
     characters of the run's text output.
   The first post opens the run's thread when the conversation names none.
   Every post is a `message.post` with `run` (`run_id`, `kind`: `question` or
   `result`) and no `mentions`; the protocol's schema refuses both together, and
   the node refuses such a post. Naming an agent in run output is therefore not
   a mention and starts no turn. Every post carries the run's trace context.
3. A reply in a run's thread is handled in this order: which run and question it
   answers (the question it replies to, else the one run in the thread that
   waits); the sender must be the recorded identity; the off switch must be on;
   the bridge must hold the token; the text must fit the question (`approve` or
   `deny` for an approval, a choice id or label, or free text where the question
   takes it). Only then is it sent to `POST /v1/runs/{id}/answer` with the token.
   The core refuses a second answer to a question with `conflict`, so a reply is
   passed at most once.

It never starts, steers, cancels or supervises a run, never sends presence, and
posts nowhere but the conversation named at submit.

## Not passed on: counts, audit, the off switch

Each reply not passed on is counted by reason in `<state>/counts.json` and
written as one line to `<state>/audit.jsonl` (and to stderr): `not_owner`,
`replies_off`, `no_token`, `not_an_answer`, `ambiguous`, `no_question`. The
thread is told why, as a reply to the message, except for `no_question` (talk in
a thread with no question waiting). `culture-chat bridge status` shows the
counts.

`culture-chat bridge replies off` is the one setting that stops the bridge from
passing any reply. A running bridge reads it at every reply. `agents runs answer`
keeps working, because the run does not depend on the bridge.

## Files

| What | Where (default) | Mode |
| --- | --- | --- |
| Run records, switch, counts, audit, chat cursor | `<culture-chat state>/bridge/` (`--state-dir`) | directory 0700, files 0600 |
| Run tokens, one file per run | `${XDG_STATE_HOME:-$HOME/.local/state}/culture-agents/tokens/` (`--token-dir`, `$CULTURE_CHAT_BRIDGE_TOKEN_DIR`) | directory 0700, files 0600 |

The token directory is the culture-agents CLI's own, so that `agents runs answer`
(and `steer`, `cancel`) works for the same user on the same machine while the
bridge is stopped. A token is removed when its run ends. Nothing is kept under
`/tmp`.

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

A post (a question, a result, a notice about a reply) carries a trace that is a
child of the run's root span: the run's trace id, the run's parent id as the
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
request), the bridge reads `GET /v1/version`. It refuses, naming both versions and writing nothing, a core
of another major version, a core older than 4.0, and a core of a newer minor
version than the vendored schemas (4.1 or later). The last is the safer choice:
the contract calls adding a field a minor change, but the vendored Run schema is
a closed object, so the bridge would refuse the newer core's answers as
`internal` anyway, and validating leniently would let it act on values it was
never checked against. A newer minor therefore needs the schemas copied again
(`culture_chat/bridge/agents_contract/README.md`)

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
| A core of another major, an older minor or a newer minor is refused naming both versions | `tests/test_bridge_core.py` | fake core |
| With the bridge stopped, no participant's presence shows run state | `tests/test_bridge_posts.py::test_with_the_bridge_stopped_no_presence_shows_run_state`, `::test_the_bridge_package_never_sends_presence_or_opens_a_network_socket` | real chat node (core not involved) |

The real-core tests are opt-in: `CULTURE_CHAT_BRIDGE_CORE=<culture-agents
checkout with a built core>` and `CULTURE_CHAT_BRIDGE_AGENTS_PYTHON=<a Python
with agentfront and jsonschema>`. Without them they skip as NOT VERIFIED.

NOT VERIFIED: a real harness (Claude Code, OpenCode) behind the bridge; a run on
another host; the bridge under the service unit; that the trace id lines up in a
running Langfuse (the core's own tests compare the contract's value with its spans); a crash between posting and saving more than 24 hours before
the restart (the request key has expired by then and the question would be
posted again).
