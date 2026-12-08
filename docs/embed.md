# The embed program (`culture-chat embed`)

Status: built (D3 part two, task t14), tested against a real node, the test
Postgres as the embed role, and a stand-in for the model gateway on loopback.
The program itself was not run against a real gateway (NOT VERIFIED, see
[below](#not-verified)); the embedding request it sends was answered by a real
gateway ([below](#the-gateway), "The request"). It follows design record Decision 10 (culture-agents
`docs/d3/part-two-design.md`) and the owner's answer to q1 of the part two spec.

## What it does

A program of its own on the node, a client of the node's Unix socket like the
bridge. It:

1. signs in with an account that carries the `embed` mark, at client protocol 2,
   and asks the node which rooms it may read (the `rooms` query lists exactly the
   rooms the mark names; [`protocol/client-v2.md`](protocol/client-v2.md), "The
   embed account");
2. replays each of those rooms after the last position it read, reading the
   replay as a stream (never held whole), and queues each new `message.post` with
   text (at most 1000 waiting; a room cut short is read on, the next pass, from
   the last event taken, never from the start). The node has 30 seconds for each
   batch of 500 events of a replay (a deadline per batch of progress, not per
   replay). A room that cannot be read (a refusal, a timeout, a broken session) is
   logged once and left for the next pass; the rooms after it are still read;
3. drops from the queue the messages that already have a vector;
4. for each message in the queue whose wait is over, in order: reads the
   gateway's status, and unless it says a fresh `admit: true`, sends nothing and
   ends the pass; else sends one embedding request and writes the vector. There
   is never more than one request in flight;
5. saves each room's position (below), waits `interval_s` (default 5 seconds)
   and starts the next pass.

**Positions.** Each room's position is kept in `<state>/embed-positions.json`
(room ids and numbers only, mode 0600, written atomically when it changed), so
a restart reads on from where the last run was. A room's saved position is held
back to just before its earliest message not embedded yet (waiting or set
aside), so such a message is read again after a restart; the messages that
already have a vector are skipped then. A file that cannot be read is logged
and the rooms are read from the start.

Messages are delivered whether it runs or not: the node never waits for it.

## The gateway

- **Address.** `http://<loopback ip>:<port>` in the configuration: an address of
  127.0.0.0/8 or `::1`, written as such. A name (`localhost` included), another
  host, `https`, a path or a user is refused when the configuration is read
  (exit 1), and the client refuses a non-loopback host again before it opens a
  connection. It follows no redirect and reads at most 1 MiB of an answer.
- **The key.** `CULTURE_CHAT_GATEWAY_KEY`, from `<state>/gateway.env` (mode 0600),
  sent as `Authorization: Bearer` with both requests; never in a unit, a command
  line or a log. It must be printable ASCII without spaces or control characters,
  at most 512 characters: another key is refused at start (exit 1, the message
  does not quote it), and the client checks it again before it builds a header.
  Every failure of the HTTP library is reported as fixed words and the
  exception's type only, so no library message can carry the key.
- **Deadlines.** Each request has one deadline for the whole of it (connect,
  send, the answer read in full): 1 second for the status, 30 seconds for an
  embedding. A gateway that trickles its answer is cut at the deadline, not only
  after a silent read. SIGTERM is seen within about 0.1 seconds during a request
  to the gateway and within about 0.25 seconds during a replay from the node; the
  program then exits 0. A node's hello or rooms query (at most 30 seconds) or a
  database statement (at most 10 seconds) in flight finishes first.
- **The admission signal.** `GET /status`, within 1 second in all. Its four top-level
  fields (lobes-cli 0.99.0, issue 346; the same reading as culture-agents
  `core/src/runs/gateway.ts`): `admit` (boolean), `at` (RFC 3339),
  `stale_after_s` (a finite number above 0 and at most 600 seconds: a window of
  hours or days is not a freshness window) and, on a hold, `reason`. Only a
  well-formed, fresh `admit: true` lets a request go. A hold, no `admit` field
  (a gateway without the signal), a field of the wrong type, a `NaN`, `Infinity`
  or `-Infinity` anywhere in the document, a sample older than
  `stale_after_s` or stamped more than 5 seconds ahead, a body that is not a JSON
  object, an error status, a redirect, a refused connection or no answer in time:
  each is "do not send". A hold is logged once when it starts (with the gateway's
  reason) and once when it ends.
- **The request.** `POST /v1/embeddings` with
  `{"model": <model>, "input": <the message's text>, "dimensions": 256, "prompt_name": <prompt name>}`.
  The model and the prompt name are the node's setting ([below](#the-model));
  by default `gemma2-embed` and `document`, Decision 10's model and its "document
  prompt", named as EmbeddingGemma's prompt table names it (lobes-cli
  `docs/embeddinggemma-2.md`). A `prompt_name` of `null` in the configuration
  leaves the field out of the request. The dimensions are always 256, the size
  of the database's column. The answer must hold one vector of 256 finite
  numbers (`data[0].embedding`).
  Checked by hand against a real gateway (lobes model gateway 0.99.0): the
  request with `gemma2-embed` and `document` was answered with one vector of 256
  numbers (served as google/embeddinggemma-2), and so was the request with
  `Qwen/Qwen3-Embedding-0.6B` at 256 dimensions, with and without `prompt_name`.
  These were single requests, not the program running.
- **Failures.** A failure of the gateway as a whole is told apart from a failure
  of one message:
  - the gateway as a whole (unreachable, a hold, a status that cannot be read, a
    429, a redirect, or a 401, 403 or 404 answer to an embedding request):
    nothing is counted against any message; the pass ends and the next one tries
    again. A 401 or 403 is about the key. A 404 is about the model: the gateway
    of a mesh answers it while the machine that serves the model is away, and
    for a name it does not know. A 503 whose `error.code` is `role_unverified`
    (that machine has just come back and is not verified yet) reads the same
    way. In each case every message would get the same answer, so the messages wait and
    `status` shows the reason as `failing` until a pass ends another way
    (a message embedded, nothing to do, or the gateway saying hold). The same
    statuses from the gateway's `/status` are a hold, shown as `holding`;
  - one message (an answer that is not 256 finite numbers within float32's range,
    which pgvector stores; an answer over 1 MiB; the database refusing that one
    vector for its data): one attempt is counted against it, it waits 30 seconds
    (doubled after each attempt, at most 30 minutes) while the queue moves on to
    the next message, and after 5 attempts it is set aside. Any other 4xx
    (the gateway refusing that message, a 400 or a 422 for example) sets it aside
    at once;
  - a 5xx, a deadline passed or an answer broken off may be either: it counts as
    that message's failure, unless 3 different messages in a row ended that way,
    which reads as the gateway failing: their attempts are forgotten and nothing
    more is counted until a message gets an answer again. Three different messages
    that each fail with a 5xx of their own, in a row, are therefore taken for a
    failing gateway and are not set aside (not told apart).
- **Set aside.** A set-aside message is kept in a list of at most 1000 (with its
  id, its room and the reason; past 1000 the oldest leaves the list, with a log
  line, and is not tried again), counted as `set_aside` in the status document,
  and tried again 6 hours after it was set aside, or after a restart (its room's
  saved position is held back before it). Each failure is logged with the
  message's id and room, never its text.
- **Any other error in a pass** (for example a malformed frame from the node) is
  counted as a failed pass (`failed_passes` in the status document), its type
  logged once, and the next pass runs as usual: it never ends the program. A
  crash that does end it is written to the status document as `crashed` (the
  exception's type) before the program exits, so it never reads as a clean stop.

Where the gateway forwards the lane to another machine of the owner's mesh, the
message's text goes there (Decision 10, approved): never outside the mesh. The
text goes to the gateway and nowhere else: no log line, error or vector row holds
it.

## The model

A gateway serves only the lanes its operator wired, so the model is a setting of
the node, in `<state>/embed.json`:

- `model` (optional, default `gemma2-embed`): the embedding model as the gateway
  names it, 1 to 200 characters of printable ASCII without spaces or control
  characters.
- `prompt_name` (optional, default `document`): the request's `prompt_name`, 1 to
  64 such characters, or `null` to send no `prompt_name` at all (a model without
  prompts).

Another value is refused when the configuration is read (exit 1, the message
names the key). The dimensions are not a setting: they are 256, the size of the
database's column.

Each vector is written with the name of the model that made it (`model` in the
`vectors` table). The web program reads the same `<state>/embed.json` and draws
only the vectors of the model it names (`gemma2-embed` when the file is
missing; the model it read last while the file is there and cannot be used,
which is `gemma2-embed` too when the web program has read no usable file since
it started): vectors of two models are two different spaces
and are never drawn together ([`web.md`](web.md), "The drawing"). When the embed
program runs with `--config` naming another file, the web program does not see
that file: keep the model in `<state>/embed.json`.

**When the model changes.** Restart the embed program (its unit) right after
changing `model`: it reads `embed.json` once, at its start, while the web program
reads it for each answer. Until the restart the page draws the new model's
vectors and the program still writes the old model's, and the messages embedded
in between are never drawn and never embedded again. While the file is there
and cannot be used (half written, not JSON, a bad name), the web program keeps
the model it read last. It remembers that model only while it runs: a web
program started while the file cannot be used draws `gemma2-embed` until the
file can be read.

The `vectors` table keeps one vector per message id,
whatever its model. So after a change of `model`:

- the messages embedded before keep their vector of the old model; they are not
  embedded again. The program skips every message that has a vector of any
  model, and each room's saved position is past them anyway;
- the drawing shows only the new model's vectors, so it holds only the messages
  embedded after the change; the older messages are not drawn (the page counts
  them among the room's messages, not among those drawn). An open page that
  sees the model change reads the drawing again from the start;
- the old vectors stay in the table (nothing deletes a vector, below).

Embedding the old messages again with the new model is not built (planned). By
hand, the operator would remove the old model's rows as the database's owner
role (the embed role may not delete) and remove `<state>/embed-positions.json`
while the program is stopped, so its next start reads the rooms from the start
and embeds every message that has no vector; this procedure follows from the
code and was not run (NOT VERIFIED).

## The vectors

Written to the `vectors` table (`message_id`, `room`, `embedding vector(256)`,
`model`), one row per message id, under the configured model's name; a second
write of an id changes nothing, even under another model. The
program connects as a login role of `<database>_embed`, named after the chat's database
([`database.md`](database.md), "The programs' roles"), which may only insert
vectors and read their message ids; it never migrates and refuses a schema it does
not know, and refuses to start (exit 2) as a role with more rights (one that can
read people, a superuser, a member of another role; `database.md`). Vectors are
not events and are not sent over links.

**No vector is ever deleted (planned).** Nothing deletes a vector: not when its
room leaves the account's `embed` mark, not when the room or the message is
gone. A room taken off the mark is no longer read, and its vectors stay in the
table, still drawn on the page for the messages a person's node session returns.
Deleting them is not built.

The page draws them ([`web.md`](web.md), "The drawing").

## Running it

```bash
culture-chat accounts add thor-embed            # prints the secret once
culture-chat accounts embed thor-embed --rooms <room-id>[,<room-id>...]
culture-chat embed [--config PATH] [--socket PATH] [--json]
```

- `<state>/embed.json` (or `--config`), no secret:
  `{"gateway": "http://127.0.0.1:<port>", "interval_s": 5, "model": "gemma2-embed", "prompt_name": "document"}`
  (`interval_s`, `model` and `prompt_name` optional, [above](#the-model)). The
  rooms are not here: the account's mark is the one place that names them.
- `<state>/embed.env` (mode 0600): `CULTURE_CHAT_AGENT`, `CULTURE_CHAT_CREDENTIAL`
  and `CULTURE_CHAT_PG_DSN` (the embed role's address and password).
- `<state>/gateway.env` (mode 0600): `CULTURE_CHAT_GATEWAY_KEY`.

At start it checks the database as its role; then one readiness line goes to
stdout (with `--json`: `{"embedding": true, "gateway": "<host>:<port>", "model": "<model>"}`). It runs
until SIGTERM or SIGINT and exits 0. Exit 1 for an invalid configuration, 2 when
the account, the key or the database is missing or does not answer. Log lines go
to stderr, prefixed `culture-chat embed:`. The unit (`service install
--with-embed`) is in [`service.md`](service.md).

## Tests

| What | Test |
| --- | --- |
| while the stand-in says hold, it counts 0 embedding requests (and 0 rows) | `tests/test_embed_program.py::test_while_the_gateway_says_hold_no_request_is_sent` |
| a status that cannot be read sends nothing | `tests/test_embed_program.py::test_a_status_that_cannot_be_read_sends_nothing` |
| one request at a time, each named message once, a restart embeds nothing twice | `tests/test_embed_program.py::test_on_admit_each_named_message_is_embedded_once_one_at_a_time` |
| no message text in a log line | `tests/test_embed_program.py::test_no_message_text_reaches_a_log_line` |
| one failing message holds nothing; attempts, waits, set aside, retried after the long wait and after a restart; the gateway as a whole counts nothing; an unexpected error fails a pass; a crash is written | `tests/test_embed_failures.py` |
| a replay as a stream with a deadline per batch, read on from the last event, one room's failure, positions in a 0600 file | `tests/test_embed_follow.py` |
| the key never sent or quoted, the deadline of a whole request, a stop during a request, float32's range, an answer over 1 MiB | `tests/test_embed_gateway_failures.py` |
| the admission rules, the loopback rule, the request's shape | `tests/test_embed_gateway.py` |
| `model` and `prompt_name`: defaults, each refusal, the request with the configured names and without `prompt_name` when `null`, the web's reading of the file, the model in `status` | `tests/test_embed_model.py` |
| vectors written under the configured model; a change of model embeds only the new messages | `tests/test_embed_program.py` |
| the process: readiness (with the model), the configured model sent and written, SIGTERM (during a request too), exit codes, a key refused at start | `tests/test_embed_cli.py` |
| the account sends nothing and reads only the named rooms | `tests/test_embed_account_node.py` |

The counts are the stand-in's own (`tests/embed_support.py`), never the program's
log. The stand-in also counts the status reads, which are requests too: a hold
is known only by asking.

## NOT VERIFIED

- The program running against a real gateway: the four status fields as a
  running gateway serves them (design record, "Before part two": the gateway on
  the x86_64 acceptance machine did not serve them), and the key's header. Single
  embedding requests with `gemma2-embed` and `document`, and with
  `Qwen/Qwen3-Embedding-0.6B` with and without `prompt_name`, were answered by
  a real gateway with 256 numbers ([above](#the-gateway)); other model names were
  not tried.
- The time a large room takes: a replay is read as a stream in passes of at most
  1000 messages, read on from the last event taken, and positions survive a
  restart; but the node scans its whole log after the position asked for, and a
  scan that sends no event of the room for 30 seconds still times out. No large
  room was measured.
- The `status` and `doctor` reports of the embed program are built
  ([`service.md`](service.md)): the model it asks for, messages waiting (at most the 1000 it
  keeps queued, shown "at least" then), whether the gateway said hold, and whether the program
  runs. Those are the values
  it last saw; the gateway is never asked.

## Beside the compact program

The compact program ([`compact.md`](compact.md)) reuses this program's gateway
client and admission reading, and asks the gateway's chat model. The two are
separate processes, each with at most one request in flight, so at most two
requests reach the gateway at the same moment (one embedding, one chat), and
neither sends while the gateway says hold. No lock spans the two processes; the
design record asks for none.
