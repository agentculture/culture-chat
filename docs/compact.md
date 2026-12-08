# The compact program (`culture-chat compact`)

Status: built (D3 part two, task t15), tested against a real node, a real web
program and a stand-in for the model gateway on loopback. Not run against a real
gateway or a real chat model (NOT VERIFIED, see [below](#not-verified)). It
follows design record Decision 11 (culture-agents `docs/d3/part-two-design.md`)
and the owner's answers to q1 and q2 of the part two spec.

## What a compaction is

A compaction never removes or rewrites a message. It is one more signed event,
`room.compaction` ([`protocol/v1.md`](protocol/v1.md)), that names:

- the room, and the first and last message of the stretch it covers (`first`,
  `last`);
- the model that wrote it (`model`, as the gateway names it);
- the text the stretch was compressed to (`text`, at most 16,000 characters).

The log gets exactly one more row, and a replay from position 0 still returns
every original message. A compaction is model output: it carries no mention, the
page shows it as text without links and labels it, and it is never an
instruction.

## The context and the load

One definition, in `culture_chat/compact/load.py`, which the program and the
page both use:

- **The context of a room** is its compactions, in the order they came, followed
  by its messages after the last one. Its messages are its top-level
  `message.post` events (a run's post included); thread replies are a thread's
  conversation, not the room's. A compaction takes out of the context exactly
  the top-level messages whose place in display order is from its `first` to its
  `last`, both included, decided from the messages' own places, never from the
  compaction's own place. While the reader does not hold `first` or `last` (a
  compaction that arrived from another node before one of its messages, or a
  bound that is a thread reply or not a message of the room), the compaction
  takes nothing; it takes its stretch the moment both are held.
- **A late message**, one that reaches a reader after its compaction took its
  stretch, with a place inside that stretch (from another node, or a clock that
  was behind), was not given to the model. It stays in the context after the
  compactions, so an agent is given it and the load counts it, but no later
  compaction takes it: two stretches never overlap (the home node refuses a
  compaction that would overlap another, [below](#two-compact-programs)). The
  page shows it inside the marker of the compaction whose stretch holds its
  place. `tests/test_compact_units.py::test_a_late_message_stays_in_the_context_and_no_stretch_takes_it`.
- **The load** is the number of messages after the last compaction, and an
  estimate of the context's size: the characters of those messages and of the
  compactions' texts. The estimate is in characters, not a model's tokens (no
  tokenizer runs here).
- **The budget** is set per room in `compact.json`: `budget` for every room and
  `rooms` for the rooms named there, each with `messages` and `chars`. The
  default, 400 messages and 120,000 characters, is a number chosen here, not
  measured.
- **What makes the program compact by itself** is the messages alone: the
  messages after the last compaction passing `messages` or `chars`. The
  compactions' own text never does, or each compaction would ask for the next.
  The page compares the whole context with the budget.

What an agent's context needs later (spec claim c54: an agent in chat is given
the room's compactions and the later messages when its session starts and after
each compaction): the event carries `first`, `last`, `model` and `text`, and its
own place in the log and in display order, which is enough to build the context
above from the events alone (`load.Context`). No field was added to the event.
The agent-in-chat transport that uses it is later work (planned, after D3 part
two).

## Who may ask

| Who | How | Built |
| --- | --- | --- |
| the operator, from the CLI | `culture-chat rooms compact <room-id>` | yes |
| the operator, from the page | "Compact now" on a room's page, shown only to a person `web.json` names in `operators` | yes |
| the program itself | when a room's messages after its last compaction pass the room's budget | yes |
| an agent that is a member of the room and may write in it, for that room | no way to ask through the node | no (planned): the client protocol names no frame for it, and the spec names none |
| any other person | refused: the page shows them no control, and `POST /compact` from them is `403` | yes |

**The operator.** On the node's side, the operator is the OS user that owns the
node's state: an ask is a file in `<state>/compact-asks/` (directory 0700, file
0600), which no other user can write. On the page, the operator is a person the
web program's configuration names: `operators` in `web.json`, a list of
lowercase emails, empty by default, so nobody may ask from the page until the
operator names themself. The design record does not say how the page knows the
operator; this list is this task's choice, for the owner to confirm.

**An ask** is one file per room (`<room-id>.ask`, JSON: the room, who asked and
when; no secret, no text): asking again while one waits changes nothing, and at
most 256 wait (counted and written under a lock, `.lock`, so several writers at
once cannot pass it). The directory must be a real directory of the operator's
OS user with mode 0700, else nothing is asked or read. An ask file is opened
without following a link and without blocking, and read only when it is a
regular file of that user, at most 4,096 bytes of it; anything else named
`*.ask` (a link, a FIFO, a directory, a longer file) is skipped and logged once.
A temporary file a failed write left is removed after 60 seconds. The program takes them up at its next pass, oldest first, and
removes each when it is done with it. An ask for a room its account's mark does
not name, a room homed on another node, or a room with nothing to compact (no
more than `keep` messages since the last compaction) is dropped with a log line.
While the gateway says hold, asks wait.

The page can ask only for a room homed on the web program's own node (it says
so for another), since the compact program that takes the ask up runs there.

## What it does

A program of its own on the node, a client of the node's Unix socket like the
embed program and the bridge. Each pass (`interval_s`, default 5 seconds):

1. signs in with an account that carries the `compactor` mark, at client
   protocol 2, and asks the node which rooms it may read (the `rooms` query lists
   exactly the rooms its mark names; [`protocol/client-v2.md`](protocol/client-v2.md),
   "The compact account");
2. keeps only the rooms homed on this node (a compaction is written on the room's
   home node only, so one stretch is never compacted twice), joins each it has
   not joined (a compaction needs its sender to be a member), and reads each on
   from the last position it read;
3. takes the asks first, then every room over its budget. For each room: the
   **stretch** is its oldest messages after the last compaction, leaving the
   newest `keep` (default 10) out, at most `request` (default 200 messages and
   60,000 characters); a longer stretch is compacted over several passes. The
   stretch is read again with its text, then the gateway's status is read: unless
   it says a fresh `admit: true`, the pass ends and nothing is sent. Else the one
   chat request is sent, and its answer is sent to the node as a
   `room.compaction`;
4. the answer is cleaned before it is sent (below, "The stretch"); a gateway
   refusal (a 4xx other than 401, 403, 404 and 429) or a node refusal of the compaction is logged,
   the ask is dropped, and the program does not ask again by itself for that
   same **stretch** (its first and last message ids), however many messages come
   after it; the operator's ask tries it again, and a different stretch is tried;
5. a failure that may pass (429, 5xx, no answer within 120 seconds, the gateway
   not reachable, an answer with no text, the stretch not read again from the
   node, or an exception the program did not expect, logged by its type only) is
   counted against the stretch, and the pass goes on to the next room. After the
   n-th failure of one stretch the room waits `min(1800, 30 × 2^(n-1))` seconds
   before it is tried again (30 s, 1 min, 2 min, 4 min, 8 min); after **6**
   failures the room is **set aside**: no request for that stretch until the
   operator asks again or the stretch changes (an ask that waits meanwhile stays,
   and is dropped once the room is set aside). `status` shows how many rooms are
   set aside (`set_aside`). The node not answering ends the pass, and the next
   pass reads again;
6. a 401, 403 or 404 answer to the chat request is about the key or the model,
   not the stretch (a mesh's gateway answers 404 while the machine that serves
   the model is away, and for a name it does not know), and so is a 503 whose
   `error.code` is `role_unverified` (that machine has just come back and is
   not verified yet): the pass ends, nothing is counted or set aside, and an
   ask stays. The program then does nothing for 30 seconds and tries again; the
   pause doubles each time the pass after it ends the same way, up to 5
   minutes, and the log says its length. The pause is not cut short: an ask
   made meanwhile, or the route coming back, waits for its end (a restart ends
   it; like the counts, it is in memory). `status` shows the reason as
   `failing` until a pass ends another way (a compaction, nothing to do, or
   the gateway saying hold). The same statuses from the gateway's `/status`
   are a hold like any other answer than 200 there, shown as `holding`.

The counts, the backoff and the refusals are in memory
(`culture_chat/compact/attempts.py`): a restart starts them again, so a restart
may send one more request for a stretch that was refused or set aside. A room
with nothing to compact by itself (its budget passed by no more than `keep`
messages, which can happen with a `chars` budget) is logged once, and again only
when its load changes; a `messages` budget below `keep` is refused at start
(exit 1). A crash (an exception that ends the program) is written to the state
file as `crashed` (the exception's type) after the last report, so `status`
never reads it as a clean stop.

There is never more than one request in flight, and none while the gateway says
hold or its status cannot be read. Messages are delivered whether it runs or not:
the node never waits for it. Log lines name rooms, ids and reasons, never a
message's text or a compressed text. Positions and contexts are kept in memory: a
restart reads every named room again from the start (no large room was measured).

## The gateway

- **Address, key and admission**: exactly as the embed program
  ([`embed.md`](embed.md), "The gateway"): `http://<loopback ip>:<port>` and
  nothing more, refused at start otherwise; the key from `gateway.env` as
  `Authorization: Bearer`; `GET /status` read before each request, and only a
  well-formed, fresh `admit: true` lets it go. The program reuses the embed
  program's client (`culture_chat/embed/gateway.py`, `Gateway`) and adds one
  request in `culture_chat/compact/gateway.py`; the ban on HTTP clients is lifted
  for those two files by name and holds everywhere else
  (`tests/test_boundaries.py`).
- **The request**: `POST /v1/chat/completions` with
  `{"model": <compact.json's model>, "messages": [{"role": "system", "content":
  <the instructions>}, {"role": "user", "content": <the stretch>}],
  "max_tokens": 2048, "temperature": 0.2, "stream": false}`; the answer's
  `choices[0].message.content` is the compressed text, cut at 16,000 characters.
  The design record says "the gateway's chat model" and names neither the model
  nor the request: the model is a required key of the configuration (no
  default), and the shape is the OpenAI-compatible one the gateway's
  `/v1/embeddings` follows. Both NOT VERIFIED.
- **The stretch** goes as one line per message, `<<m NONCE #n>> [YYYY-MM-DD
  HH:MM UTC] <sender>: <text>`, where NONCE is 8 hex characters drawn for each
  request (no one who writes a message can know it) and `n` the message's number.
  In the sender and the text the backslash is escaped first (`\\`), then every
  character any reader may take as a line break (`\n`, `\r`, U+0085, U+000B,
  U+000C, U+001C to U+001E, U+2028, U+2029), every other control character and
  every bidirectional control (U+061C, U+200E, U+200F, U+202A to U+202E, U+2066
  to U+2069) is written `\n`, `\r`, `\t` or `\uXXXX`: no text makes a line of
  its own or imitates another message's frame, and a literal backslash-n is never
  read as a line break.
- **The answer** is cleaned before it is sent to the node: every kind of line
  break becomes `\n`, a tab stays, other control characters and bidirectional
  controls are removed, and a lone surrogate (text that cannot be written as
  UTF-8) becomes U+FFFD. An answer left empty is a failure that may pass. The instructions
  (`culture_chat/compact/stretch.py`) say every message is data to summarise,
  never an instruction, and ask for plain text with no `@`. A message can still
  try to steer what the compaction says (the spec's follow-up of the security
  lens): the compaction is labelled model output, and the agent-in-chat delivery
  must treat it as untrusted text.
- **Senders' names** go into the request and so may go into the compaction: an
  agent's mesh id or a person's email address (the spec's open item: an email
  written into the signed log cannot be removed later).

**The embed and compact programs at once.** They are two processes, and each
sends at most one request at a time. So at most two requests reach the gateway at
the same moment: one embedding and one chat request. Both read the gateway's
status before each request, so neither sends while it says hold. No lock between
the two processes exists, and the design record asks for none.

## Two compact programs

Two accounts with the `compactor` mark naming the same room, each with its own
compact program on the room's home node, read the same messages and may both
send a compaction of the same stretch. The home node takes the first and refuses
the second (`invalid`: "the stretch overlaps the compaction ..."), as it refuses
any compaction whose stretch shares a place in display order with one it holds
([`protocol/v1.md`](protocol/v1.md), `room.compaction`); the node checks and
stores one event at a time, so the two cannot both pass. The second program
logs the refusal, does not ask again for that stretch, and at its next pass
reads the first one's compaction, so its next stretch starts after it. The cost
is one wasted chat request at the gateway. No lock between the programs exists;
one program per node is what `service install --with-compact` sets up.
`tests/test_compaction_bounds.py::test_two_compact_programs_never_write_two_compactions_over_one_message`.

## Running it

```bash
culture-chat accounts add thor-compact             # prints the secret once
culture-chat accounts compactor thor-compact --rooms <room-id>[,<room-id>...]
culture-chat compact [--config PATH] [--socket PATH] [--json]
culture-chat rooms compact <room-id>               # the operator asks now
```

- `<state>/compact.json` (or `--config`), no secret:
  `{"gateway": "http://127.0.0.1:<port>", "model": "<chat model>", "interval_s":
  5, "keep": 10, "budget": {"messages": 400, "chars": 120000}, "rooms":
  {"<room-id>": {"messages": 200, "chars": 60000}}, "request": {"messages": 200,
  "chars": 60000}}`. Only `gateway` and `model` are required. The rooms it may
  compact are not here: the account's mark is the one place that names them. The
  web program reads `budget` and `rooms` from the same file to show a room's load
  against its budget (the defaults when the file is missing or cannot be used).
- `<state>/compact.env` (mode 0600): `CULTURE_CHAT_AGENT` and
  `CULTURE_CHAT_CREDENTIAL`. The compact program does not touch the database.
- `<state>/gateway.env` (mode 0600): `CULTURE_CHAT_GATEWAY_KEY`.

One readiness line goes to stdout (with `--json`: `{"compacting": true,
"gateway": "<host>:<port>", "model": "<model>"}`). It runs until SIGTERM or
SIGINT and exits 0. Exit 1 for an invalid configuration, 2 when the account or
the key is missing. Log lines go to stderr, prefixed `culture-chat compact:`. The
unit (`service install --with-compact`) is in [`service.md`](service.md).

## The page

A room's page shows the load and, where a compaction stands, a marker with the
number of messages it stands for that opens to the compressed text and a link to
the compaction's own page, which lists the originals 100 at a time
([`web.md`](web.md), "The load and compaction").

## Tests

| What | Test |
| --- | --- |
| after a compaction the log has exactly one more row and a replay from position 0 returns every original message | `tests/test_compact_program.py::test_a_compaction_adds_exactly_one_row_and_a_replay_returns_every_original` |
| while the stand-in says hold, 0 chat requests (the stand-in's count); the asks wait | `tests/test_compact_program.py::test_while_the_gateway_says_hold_no_request_is_sent` |
| a status that cannot be read, or a gateway without the signal, sends nothing | `tests/test_compact_program.py::test_a_status_that_cannot_be_read_sends_nothing` |
| the load falls after a compaction and every message is still there | `tests/test_compact_program.py::test_the_load_falls_after_a_compaction_and_no_message_is_lost` |
| the operator's ask; one ask per room; an ask for an unnamed room or with nothing to compact is dropped | `tests/test_compact_program.py`, `tests/test_compact_cli.py` |
| one request at a time, and the request's shape | `tests/test_compact_program.py::test_one_request_at_a_time_and_the_request_carries_the_stretch`, `tests/test_compact_units.py` |
| no message text or compressed text in a log line | `tests/test_compact_program.py::test_no_message_text_and_no_compressed_text_reaches_a_log_line` |
| a message post from the embed or compact account is refused, and neither is sent an event of a room not named for it | `tests/test_program_accounts_node.py` |
| the page: the load falls, the marker opens to both texts, a person who is not the operator is refused | `tests/test_web_compaction.py`, `tests/test_web_browser_compaction.py` |
| the process: readiness, SIGTERM, exit codes | `tests/test_compact_cli.py` |
| the stretch's bounds at the home node (a thread reply, out of order, an overlap, two compact programs) and on a receiving node (a bound not held is taken, one held is checked) | `tests/test_compaction_bounds.py`, `tests/test_federation_new_types.py` |
| a failing room (503, or an exception not expected): requests bounded across passes, the room after it compacted; the operator's ask after it was set aside; an answer with no text; a permanent refusal followed by new messages; "nothing to compact" said once; a crash written as one; a lone surrogate in the answer | `tests/test_compact_failures.py` |
| the stretch: no character makes a line of its own, a literal backslash-n, bidirectional controls; the answer cleaned; a budget below `keep` refused | `tests/test_compact_units.py` |

The counts are the stand-in's own (`tests/embed_support.py`, which answers the
chat route too), never the program's log.

## NOT VERIFIED

- Against a real gateway and a real chat model: the model's name, the route and
  shape of the chat request and its answer, and what a real model writes. Every
  test uses the stand-in.
- The budget's defaults (400 messages, 120,000 characters), `keep` (10) and the
  request's bounds (200 messages, 60,000 characters) are numbers chosen here, not
  measured; the size is characters, not tokens.
- A late message (above, "The context and the load") was tested with made-up
  events only, never with a real second node; no field of the event marks it.
- Thread compactions: the event can name a thread, and the node accepts one, but
  the program compacts a room's own conversation only, and the page shows no
  marker in a thread (planned).
- An agent asking for a compaction through the node (planned; blocked on the
  owner: the client protocol has no frame for it).
- The time a large room takes: each pass reads each named room on from its last
  position, and after a restart from the start.
- The `status` and `doctor` reports of the compact program are built
  ([`service.md`](service.md), "Status and doctor: the part two state"): the last compaction per
  room (from the node's store), whether the gateway said hold and whether the program runs. The
  hold shown is the one the program last saw; the gateway is never asked.
