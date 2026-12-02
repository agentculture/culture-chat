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
2. replays each of those rooms after the last position it read, until the node
   says `caught_up`, and queues each new `message.post` with text (at most 1000
   waiting; a room cut short is read on from the last message taken);
3. drops from the queue the messages that already have a vector;
4. for the message at the head of the queue: reads the gateway's status, and
   unless it says a fresh `admit: true`, sends nothing and ends the pass; else
   sends one embedding request, writes the vector, and takes the next message.
   There is never more than one request in flight;
5. waits `interval_s` (default 5 seconds) and starts the next pass.

Messages are delivered whether it runs or not: the node never waits for it.

## The gateway

- **Address.** `http://<loopback ip>:<port>` in the configuration: an address of
  127.0.0.0/8 or `::1`, written as such. A name (`localhost` included), another
  host, `https`, a path or a user is refused when the configuration is read
  (exit 1), and the client refuses a non-loopback host again before it opens a
  connection. It follows no redirect and reads at most 1 MiB of an answer.
- **The key.** `CULTURE_CHAT_GATEWAY_KEY`, from `<state>/gateway.env` (mode 0600),
  sent as `Authorization: Bearer` with both requests; never in a unit, a command
  line or a log.
- **The admission signal.** `GET /status`, within 1 second. Its four top-level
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
- **Failures.** A 4xx other than 429 is the gateway refusing that message: it is
  dropped, with one log line naming its id and room. Anything else (429, 5xx, no
  answer, a malformed answer) ends the pass and the message is tried again on the
  next one.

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
not know. Vectors are not events and are not sent over links.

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
| the admission rules, the loopback rule, the request's shape | `tests/test_embed_gateway.py` |
| the process: readiness, SIGTERM, exit codes | `tests/test_embed_cli.py` |
| the account sends nothing and reads only the named rooms | `tests/test_embed_account_node.py` |

The counts are the stand-in's own (`tests/embed_support.py`), never the program's
log. The stand-in also counts the status reads, which are requests too: a hold
is known only by asking.

## NOT VERIFIED

- Against a real gateway: the four status fields as a running gateway serves them
  (design record, "Before part two": the gateway on the x86_64 acceptance machine
  did not serve them), the `prompt_name` value, the key's header, and the shape of
  a real answer.
- The time a large room takes: a pass replays each named room from its last
  position, and after a restart from the start (positions are kept in memory
  only), with the replay held in memory. No large room was measured.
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
