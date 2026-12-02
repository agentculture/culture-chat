# culture-chat protocol contract

Protocol version **1**. Status: **approved** by the owner on 2026-11-30, like
the protocol document [`docs/protocol/v1.md`](../docs/protocol/v1.md). Since D3
part two the client frames carry their own number, client protocol **1 or 2**
([`docs/protocol/client-v2.md`](../docs/protocol/client-v2.md)); the link
protocol and the events stay at 1.

This directory holds the JSON Schemas (draft 2020-12) of every event and every
frame of the protocol, and fixtures that show valid and invalid payloads. The
schemas are the source of truth for shape. This README holds the rules a
schema cannot express; the protocol document holds the behaviour and the
reasons. The server and the Python client (both planned) validate against
these same files and reuse the same fixtures. Never copy a shape by hand into
code.

Key words: **must**, **must not** and **may** are normative.

## Files

| File | Root schema | `$defs` |
| --- | --- | --- |
| `common.json` | none | identifiers (`node`, `mesh_id`, `email`, `epoch`, `seq`, `event_id`, `room_id`, `room_name`), `hlc`, `trace`, `sig`, senders (`agent`, `person`, `node_sender`, `participant`, `sender`), `scope`, `position`, `run_id`, `run_ref`, the query paging types (`request_id`, `cursor`, `page_limit`) and small strings |
| `node.start.json`, `room.create.json`, `room.update.json`, `room.scope.json`, `member.join.json`, `member.leave.json`, `message.post.json`, `thread.close.json`, `presence.update.json`, `run.notice.json`, `room.compaction.json` | one event type, envelope included | `data`, the type's own fields |
| `event.json` | exactly one of the eleven event types: what a node delivers to a client | none |
| `envelope.json` | the relay view: any event with valid envelope fields and opaque `data` | none |
| `link.json` | one frame between two nodes | one per frame: `hello`, `resume`, `resync`, `event`, `caught_up`, `ack`, `refuse`, `ping`, `pong`, `bye` |
| `client.json` | one frame between a client and its node | one per frame: `hello`, `welcome`, `send`, `sent`, `subscribe`, `event`, `caught_up`, `error`, `ping`, `pong`, and at client protocol 2 the queries `rooms`, `members`, `threads`, `presence`, `peers` with their answers `rooms_page`, `members_page`, `threads_page`, `presence_page`, `peers_page` |
| `fixtures/` | example payloads, see [Fixtures](#fixtures) | |

Every `$id` is `https://culture.dev/contract/chat/<file>`. The URL is an
identifier only and is never fetched. `$ref`s are relative to it.

Every object sets `additionalProperties: false`, except two that are opaque on
purpose: `envelope.json`'s `data` (a relay need not know the type) and
`client.json`'s `send.data` (checked by the node against
`<type>.json#/$defs/data`). The tests fail on any other open object.

## Rules the schemas cannot express

### Events

- The id is `<node>.<epoch>.<seq>`. `node` must be the node whose key verifies
  `sig`. `seq` is at most 2^53 - 1, although the pattern allows more digits.
- An origin draws a new `epoch` at every start of its server. The first event
  of an epoch is its `node.start` with seq 1, and seq rises by one for each
  event the origin creates in that epoch. An origin must never sign two
  different events with one id.
- `room` is required on every room event and absent on `node.start`,
  `room.create` (whose own id is the room id) and `presence.update`.
- `sig` is `ed25519:` and the base64 signature over the signing input: the
  bytes `culture-chat-event-v1\n` followed by the event without `sig`,
  serialised as UTF-8 JSON with sorted keys, no whitespace and
  `ensure_ascii=False`. An event must contain no floating-point number and no
  `null` anywhere, and only ASCII keys, so that the serialisation is
  canonical. The signing input must be at most 64 KiB.
- The sender must belong to the origin: an agent's node part equals the
  origin, a node sender is the origin, a person is vouched for by the origin.
- A listed `scope` must include the room's home node (the origin of its
  `room.create`). `room.update` and `room.scope` must come from the home node
  and from the room's owner (the sender of its `room.create`).
- A `message.post` with `run` must not carry `mentions` (the schema enforces
  this) and must never be treated as a mention or an instruction.
- `presence.update` must not carry anything about runs; the closed schema
  refuses any such field.
- `run.notice` and `room.compaction` (added in D3 part two, which version 1
  allows) name an agent as their sender and carry no `mentions`. A
  `run.notice` comes only from a bridge identity of its origin and a
  `room.compaction` only from an account with the `compactor` mark, through
  the room's home node; both senders must be members of the room. Neither is
  ever a mention or an instruction.
- Every event type and every frame here has an entry in the node's rule table;
  one without an entry is refused, never allowed (`docs/protocol/client-v2.md`,
  "Every type and frame has a rule").
- The display order of a room is the sort by (`hlc.wall_ms`, `hlc.logical`,
  node, epoch, seq), with node and epoch compared as strings and seq as a
  number.
- An email is written in lowercase; a node lowercases one before use.

### Frames

- Each frame is one JSON object on one line, UTF-8, terminated by `\n`, at
  most 1 MiB.
- On a link, `hello` comes first from each side, then `resume`. `caught_up`
  marks the end of the replay range. `ack` and `refuse` refer to positions in
  the other side's log. `position` values in `event` frames rise within one
  pass; after `resync` with `position_unknown` or `id_mismatch` a new pass
  starts from position 1. After `resync` with `scope_added` the sender either
  replays one room from its log (from the room's `room.create` up to the
  `room.scope` that added the receiver, so positions start lower again) or,
  within its ordinary pass, warns that a `room.create` whose scope leaves the
  receiver out follows (positions keep rising); the receiver keeps such a
  room aside until a `room.scope` of its home node admits it
  (`docs/protocol/v1.md`, "Containment belongs to the room").
- `refuse.code` `refused_by_policy` is reserved: no node sends it (version 1
  has no local link policy).
- On a client connection, `hello` comes first, then `welcome` or `error`.
  `hello.protocol` is the client protocol, 1 or 2; at 2 the `welcome` carries
  it too, and a version 1 client gets the `welcome` it always got.
- `hello.person` (protocol 2 only) is accepted only from an account with the
  node's `web` mark, and only for a person the node's registry lists as
  approved; the node then signs that person's events.
  `request` is unique per participant for 24 hours; a repeat gets the same
  `sent`.
- A `credential` must never be logged or written to any event.
- The ten query frames (`rooms`, `members`, `threads`, `presence`, `peers` and their `_page`
  answers) exist at client protocol 2 only; a version 1 session that sends one is refused as
  an unknown frame. A page holds at most 200 items (100 by default) and at most 1 MiB, and
  carries `next` only while more follow; `after` and `next` are opaque. A room the asker may
  not see is answered as a room that does not exist. `peers` is for an agent account with
  no owner only, and holds no key, certificate or address. See
  `docs/protocol/client-v2.md` "Queries".

### Versioning

- `v` in an event and `protocol` in a link's `hello` are the major version.
- The client protocol is numbered apart (1 or 2, `client.json`); client frames
  never cross a link, so a new client protocol does not stop links.
- The only compatible addition within a major version is a new event type.
  A relay validates such an event against `envelope.json`, stores it and
  forwards it, and does not deliver it to clients (`event.json` does not
  accept it). Any other change under `contract/` that changes what validates
  is a new major version.

## Fixtures

`fixtures/<valid|invalid>/<stem>/<target>.<label>.json`:

- `<stem>` names the schema file (`message.post` is `message.post.json`;
  `link` is `link.json`).
- `<target>` is `root` for the file's root schema, or the name of one of its
  `$defs` (`link/hello.thor.json` is checked against
  `link.json#/$defs/hello`).
- An invalid fixture's label starts with the one JSON Schema keyword it must
  fail on, then a hyphen and why: `root.required-missing-text.json` fails on
  `required` and on nothing else at the top level.

Signatures in fixtures are placeholders made of zero bytes
(`ed25519:AAAA…==`). They have the right shape and are not valid signatures.
Checking real signatures is a test for the server (planned).

`tests/test_contract.py` loads every fixture against its schema: every valid
fixture must validate, every invalid one must fail for its stated keyword
only, every event type and every frame has at least one of each, and every
valid event also passes `envelope.json` and `event.json`. The tests use
`tests/schema_subset.py`, a validator for exactly the keywords these schemas
use, built on the standard library because culture-chat has no `jsonschema`
dependency; a test fails if a schema uses any other keyword.
