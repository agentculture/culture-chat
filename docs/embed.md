# The embed program (`culture-chat embed`)

Status: built (D3 part two, task t14), tested against a real node, the test
Postgres as the embed role, and a stand-in for the model gateway on loopback.
Not run against a real gateway or the real `gemma2-embed` lane (NOT VERIFIED,
see [below](#not-verified)). It follows design record Decision 10 (culture-agents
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
  `{"model": "gemma2-embed", "input": <the message's text>, "dimensions": 256, "prompt_name": "document"}`.
  The model and the dimensions are Decision 10's; `prompt_name` is its "document
  prompt", named as EmbeddingGemma's prompt table names it (lobes-cli
  `docs/embeddinggemma-2.md` documents `prompt_name`; the name `document` was not
  checked against a live gateway). The answer must hold one vector of 256 finite
  numbers (`data[0].embedding`).
- **Failures.** A failure of the gateway as a whole is told apart from a failure
  of one message:
  - the gateway as a whole (unreachable, a hold, a status that cannot be read, a
    429, a redirect): nothing is counted against any message; the pass ends and
    the next one tries again;
  - one message (an answer that is not 256 finite numbers within float32's range,
    which pgvector stores; an answer over 1 MiB; the database refusing that one
    vector for its data): one attempt is counted against it, it waits 30 seconds
    (doubled after each attempt, at most 30 minutes) while the queue moves on to
    the next message, and after 5 attempts it is set aside. A 4xx other than 429
    (the gateway refusing that message) sets it aside at once;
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

## The vectors

Written to the `vectors` table (`message_id`, `room`, `embedding vector(256)`,
`model`), one row per message id; a second write of an id changes nothing. The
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
  `{"gateway": "http://127.0.0.1:<port>", "interval_s": 5}`. The rooms are not
  here: the account's mark is the one place that names them.
- `<state>/embed.env` (mode 0600): `CULTURE_CHAT_AGENT`, `CULTURE_CHAT_CREDENTIAL`
  and `CULTURE_CHAT_PG_DSN` (the embed role's address and password).
- `<state>/gateway.env` (mode 0600): `CULTURE_CHAT_GATEWAY_KEY`.

At start it checks the database as its role; then one readiness line goes to
stdout (with `--json`: `{"embedding": true, "gateway": "<host>:<port>"}`). It runs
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
| the process: readiness, SIGTERM (during a request too), exit codes, a key refused at start | `tests/test_embed_cli.py` |
| the account sends nothing and reads only the named rooms | `tests/test_embed_account_node.py` |

The counts are the stand-in's own (`tests/embed_support.py`), never the program's
log. The stand-in also counts the status reads, which are requests too: a hold
is known only by asking.

## NOT VERIFIED

- Against a real gateway: the four status fields as a running gateway serves them
  (design record, "Before part two": the gateway on the x86_64 acceptance machine
  did not serve them), the `prompt_name` value, the key's header, and the shape of
  a real answer.
- The time a large room takes: a replay is read as a stream in passes of at most
  1000 messages, read on from the last event taken, and positions survive a
  restart; but the node scans its whole log after the position asked for, and a
  scan that sends no event of the room for 30 seconds still times out. No large
  room was measured.
- The `status` and `doctor` reports of the embed program are built
  ([`service.md`](service.md)): messages waiting (at most the 1000 it keeps queued, shown "at
  least" then), whether the gateway said hold, and whether the program runs. Those are the values
  it last saw; the gateway is never asked.

## Beside the compact program

The compact program ([`compact.md`](compact.md)) reuses this program's gateway
client and admission reading, and asks the gateway's chat model. The two are
separate processes, each with at most one request in flight, so at most two
requests reach the gateway at the same moment (one embedding, one chat), and
neither sends while the gateway says hold. No lock spans the two processes; the
design record asks for none.
