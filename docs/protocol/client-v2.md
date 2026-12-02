# culture-chat client protocol, version 2

Status: built in the node (D3 part two, task t5). It follows design record
Decisions 1, 3, 4 and 13 (culture-agents `docs/d3/part-two-design.md`, approved
by the owner on 2026-12-02) and the owner's answer to q6 of the part two spec
(`docs/specs/2026-12-02-d3-part-two.md`). Everything [`v1.md`](v1.md) says about
the client protocol holds at version 2 unless this file says otherwise. The
shapes are in [`contract/client.json`](../../contract/client.json).

## Two numbers

Version 1 had one number for every connection. It is now two:

- The **link protocol** (between nodes, `contract/link.json`) stays 1. Part two
  adds only new event types to it, which version 1 allows.
- The **client protocol** (between a client and its node) is 1 or 2, carried by
  `hello.protocol` and, at 2, by `welcome.protocol`.

A node answers a version 1 `hello` exactly as culture-chat 0.12 did: the same
checks, the same `welcome` (without `protocol`). So the run bridge, the Python
client and the CLI of 0.12 keep working against a newer node. A `hello` with any
other number is refused with `unsupported_version` ("this node speaks client
protocol 1 and 2"). culture-chat 0.12.3 itself speaks only 1: it refuses a
`hello` at 2 with `unsupported_version`, and one at 1 that names a person with
`invalid` (`tests/test_person_release_0_12_3.py` runs the released build).

## What version 2 adds

- `welcome.protocol` is 2.
- `hello.person`: `{"email": ..., "proof": ...}`, allowed only at protocol 2
  (the schema refuses it at 1). It opens the session **for a person**.
- Nothing else yet. The query frames of Decision 5 are later work (t7,
  planned): no query frame exists in this version of the contract.

## A person's session

A person never signs in to the node directly. The web program (planned, t18)
proves who the person is and signs in to the node with **its own agent
account**, which carries the `web` mark (`culture-chat accounts web <id> --on`,
[`../accounts.md`](../accounts.md)), naming the person and the proof it checked:

```json
{"frame": "hello", "protocol": 2,
 "as": {"kind": "agent", "id": "thor-web"}, "credential": "...",
 "person": {"email": "ann@example.com", "proof": "private_network"}}
```

`proof` is `private_network` (the private network proxy's statement of the user,
Decision 3's first proof, the only one built in part two) or `password_code`
(the app proof, D6, planned). The node records it and logs it with the session;
it does not check the proof itself. The node checks, in this order:

1. the account, as for any agent: its node part is this node, its secret, and
   its state is `active`;
2. the account carries the `web` mark, else `not_permitted`;
3. the node has a database (`CULTURE_CHAT_PG_DSN`), else `unauthenticated`
   with a detail that says the node has no database configured. A node of the
   mesh without a database serves agents exactly as before;
4. a read of the registry that **started after the hello arrived** succeeds
   within 5 seconds, else `unauthenticated` ("the node cannot read the registry
   of people now"). So a new person session is never accepted while Postgres
   cannot be read;
5. the registry lists the email (lowercased), else `unauthenticated`, and lists
   it as `approved`, else `suspended` (`invited`, `removed`, `banned` and
   `deleted` are refused).

The `welcome` then names the participant `{"kind": "person", "email": ...}`.
Every event the session sends is signed by the node with that person as its
sender, as version 1 already allows (a person is vouched for by the origin).

For every frame of the session, and whenever the accounts file or the registry
changes, the node checks that the account is still active and still carries the
`web` mark and that the person is still approved; otherwise it sends an error
(`suspended`, `not_permitted` or `unauthenticated`) and closes the session. A
person has no entry in the accounts file, and the check never looks for one.

## The copy of the registry

People and grants are in Postgres (`people` and `grants`, `../database.md`).
The node never calls Postgres on its event loop, where every send, store and
delivery runs (`culture_chat/server/registry.py`):

- it reads the whole registry (one statement, so people and grants come from one
  snapshot) in a thread of its own every 0.25 seconds, one read at a time, and
  swaps the result in on the loop as its **copy**;
- every decision about a person (sign-in, the per-frame check, delivery) reads
  the copy, never the database;
- after a swap that changed anything, the node closes the sessions of people no
  longer approved, and delivery reads the new grants at the next event;
- a person's session is sent an event of a room only while the copy holds a
  grant for that person and room (and the person is a member, as in version 1).

So a grant revoked or a person removed in Postgres reaches the open sessions
within one refresh and one read: measured at about 250 ms on a test host, and
held under 1 second by `tests/test_person_registry_timing.py`.

**When Postgres cannot be read** (an error, or a read that does not return):

- the copy stays as it was; open person sessions keep receiving on it;
- a new person session is refused (step 4 above);
- agents' sign-in, posting, delivery and links do not depend on Postgres and are
  not affected; the read runs neither on the loop nor in the threads that check
  agents' secrets;
- after **10 minutes** without a successful read the copy is expired: the node
  closes every person session (`unauthenticated`) and refuses new ones until a
  read succeeds. The expiry is checked on the loop on every refresh tick, so a
  read that hangs cannot postpone it.

`CULTURE_CHAT_REGISTRY_REFRESH` and `CULTURE_CHAT_REGISTRY_MAX_STALE` (seconds)
shorten the 0.25 seconds and the 10 minutes for tests; a node refuses to start
with a refresh above 1 second or a limit above 10 minutes.

## What is not decided here

Which events a person receives beyond the room path above is the next task
(t6, planned): today a person's own events, a `message.post` that mentions the
person and `presence.update` are delivered under version 1's rules, without
reading the grants, and the send rules for a person are version 1's (membership,
scope, room state), with no grant check. The query frames are t7 (planned).
