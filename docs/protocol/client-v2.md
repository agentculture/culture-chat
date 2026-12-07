# culture-chat client protocol, version 2

Status: built in the node (D3 part two, tasks t5, t6 and t7). It follows design record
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
- The five query frames of Decision 5 and their answers (below, "Queries"). A version 1
  session that sends one is refused as an unknown frame (`invalid`), as it always was.

## A person's session

A person never signs in to the node directly. The web program (`culture-chat web`, [`../web.md`](../web.md))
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
5. the registry lists the email, else `unauthenticated`, and lists
   it as `approved`, else `suspended` (`invited`, `removed`, `banned` and
   `deleted` are refused).

An email is lowercase everywhere: the hello's pattern refuses any other (`invalid`), the
registry's tables refuse any other (migration 0004, [`../database.md`](../database.md)), and
the node's copy skips a row that is not lowercase, so no second spelling of a person decides
that person's state.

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

## Who may reach what

Status: built in the node (D3 part two, task t6), from the four access rules of
irc-lens as the culture-agents spec of 2026-11-30 states them (claim c8) and
design record Decision 4. The node applies them at the moment of each event,
from its copy of the registry (`culture_chat/server/access.py`,
`culture_chat/server/rules.py`, `culture_chat/server/delivery.py`).

1. **Guests** reach only rooms marked as sandbox and send only an allow-list.
   **Guests are off**: no variable, flag or file turns them on, so no session is
   a guest in this delivery. The rule and its test exist
   (`tests/test_guest_rule.py`, on a node built in the test's own process with a
   guest policy). For a guest: event types `member.join`, `member.leave`,
   `message.post` and `presence.update`; frames `send`, `subscribe` and `ping`;
   rooms in the sandbox only, whatever grants the person holds. Turning guests
   on, and the sandbox itself, wait for D6 (the owner's answer 9).
2. **A person** reaches a room only while holding a grant for it (below). A grant has a
   **level**, `read` or `write` ([below](#a-grants-level)).
3. **A personal agent** is an agent account the operator gave an owner
   (`culture-chat accounts owner <mesh-id> --person <email>`, [`../accounts.md`](../accounts.md)).
   It signs in as any agent does, at protocol 1 or 2, and then is held to its
   person's grants exactly as the person is: the same rooms, at the same level, the same sends
   (it creates a room only where its person may, [below](#a-person-creates-a-room)). It is sent a `message.post` that
   mentions it only when its person wrote it; such a post from anyone else is
   not sent to it at all. Version 1 has no direct messages, so the rule is built
   for mentions only. On a node without a database it reaches no room. Changing
   an account's owner closes its open sessions. An `owner` that is in the accounts file but
   is not a lowercase email (a hand edit) never makes the account an agent with no owner:
   the account opens no session (`not_permitted`) and reaches no room. A sign-in that cannot
   read the owner (the accounts file turned unusable after the secret was checked) is
   refused with `unauthenticated`, never opened as an agent with no owner.
4. **One registry feeds every surface.** Every decision reads the node's one
   copy of the registry, whichever program opened the session. One test runs
   the same identity and the same attempts through the page, the Python client
   and a personal agent and compares the outcomes item by item
   (`tests/test_surface_agreement.py`): rooms, join, history, post, subscribe,
   members, threads, presence and delivery, then a revoked grant on each
   surface. One attempt has no way in on a surface: the page has no request that
   subscribes to one room (it follows every room through its one event stream),
   so that row is named as not offered and its delivery is compared instead. A
   refusal the page shows as a status, not as the node's code, matches any code.

### What a person may do

A person (and a personal agent, with its person's grants) may:

- join, post, reply (`reply_to`), post in a thread, close a thread (as its
  root's sender) and leave, in a room it holds a grant for, under the same
  room rules as an agent (membership, scope, an archived room, a closed thread);
  with a grant at level `read` only join and leave
  ([below](#a-grants-level));
- set its own presence;
- subscribe to the rooms it holds a grant for, or to all of them.

- create a room, and then see, join, post in, update and re-scope it
  ([below](#a-person-creates-a-room));

A person may not:

- change a room it does not own (`room.update`, `room.scope`: `not_permitted`),
  send `run.notice` or `room.compaction`, or post run output (`not_permitted`);
- send anything in, or subscribe to, a room it holds no grant for
  (`not_permitted`). The answer is the same whether the room exists or not, so
  a refusal never tells a person that a room exists.

### A grant's level

Status: built (owner's decision of 2026-12-02). A grant carries a level, `read` or `write`
(`grants.level`, migration `0003_grant_level.sql`; every grant that existed became `write`).

- **`read`**: the person sees the room, as with any grant: delivery, replay, `subscribe`, the
  query frames and presence are the same. The person sends nothing into it: not `message.post`
  (a post, a reply or a post in a thread), not `thread.close`, not `room.update` or
  `room.scope` (even as the room's owner, after a downgrade), and not `member.leave` naming
  another participant. The refusal is `not_permitted` with the detail
  `this grant is read-only: the room may be read, not written to`. The person already sees
  the room, so the detail leaks nothing; a room the person cannot see at all is refused as
  before, with the detail of a room that does not exist.
- **`write`**: everything a grant allowed before.
- **How a reader follows a room.** In this protocol a session follows a room by being a
  member of it: delivery, replay and `subscribe` are limited to the rooms the session has
  joined. So `member.join` and a participant's own `member.leave` are **not** writing and
  stay open to a reader. Joining adds the reader to the room's members (the `members`
  query and the `member.join` event show it, as for any member); it adds nothing to the
  conversation. A reader who must not be seen at all cannot be kept out of the member list in
  this protocol, and the rule is kept this simple on purpose: a level never changes what is
  delivered, only what may be sent. Presence is a participant's own state and is not tied to a
  room, so a reader sets its own presence as anyone does.
- **The creator** of a room holds `write` on it (the grant the node records is `write`). An
  operator may lower it in the registry like any grant.
- **A personal agent** is held to its person's level in each room, exactly as to the person's
  grants.
- **A guest** is unchanged (the sandbox, the allow-list; guests are off).
- **The one rule.** `Registry.may_send` (the copy) is read through `Reach.send_ok`
  (`culture_chat/server/access.py`, beside `Reach.room_ok`, "may see"), and `rules.check`
  consults it once for every event type whose rule is not membership-only
  (`Rule.write`, `rules.EVENT_RULES`), for every person and personal-agent send. The `rooms`
  query reads the same function for `writable`. There is no second copy of the test.
- **A change of level** in Postgres reaches the copy with the same read as a revoked grant
  (under 1 second): a person downgraded from `write` to `read` keeps receiving, and its next
  send is refused. `tests/test_grant_levels_node.py` shows it on a real node.

### The rooms query

`rooms` answers the rooms the asker may see (a page at a time). Each item has `id`, `name`,
`home`, `archived`, `joined`, `title` and `topic` when set, and **`writable`**: whether the
asker may send into the room now, so a page can hide its composer. It is `false` for a grant at
level `read`, and `true` for a grant at `write` and always for an agent with no owner (the
rooms' own rules, membership among them, still decide a send, as before). `writable` is the
level, not membership: a writable room the asker has not joined still refuses a post with
`not_member`. The answer is built from `access.may_send`, the same function the send rules use.

### A person creates a room

Status: built (owner's decision of 2026-12-02; before it a person created no room). An
approved person sends `room.create` as an agent does, with the same checks (a valid scope
that includes the node, a name the node does not hold yet). The room's home is the node,
and its owner is the person, as the sender of the event (the rule for every room's
owner, `protocol/v1.md`).

**The problem.** A person holds grants per room id, and a room's id is the id of its
`room.create` event, so a person cannot hold a grant for a room that does not exist yet.
The registry in Postgres stays the single source of who may reach a room, and the node's
event loop makes no Postgres call.

**Two designs weighed.**

- (a) *The node writes the grant to the registry off the loop and adds it to its copy at
  once.* The registry stays the one source: the web program, the operator and a restart see
  the same row. The cost is a write path from the node (one `INSERT ... ON CONFLICT DO
  NOTHING`) and a rule that stops a refresh from taking the grant away before the row is
  readable.
- (b) *The copy treats "created by this person" as a grant, derived from the room's creator
  in the node's own store.* No write, and it survives a restart by construction. It was not
  chosen: the grant would exist in the node's store and in no row, so the operator could not
  see or remove it in the registry (the registry would no longer be the single source),
  the web program could not list it, and a second rule would sit beside the grants.

**Chosen: (a).** The steps, for a person or a personal agent's creation:

1. The rule table lets `room.create` through for a person and for a personal agent whose
   person is approved on a node that has a registry (else `not_permitted`).
2. Before the event is stored and delivered, the node adds the grant for (the person, the
   new id) to its copy (`Registry.expect`, on the loop, no I/O), so the creator is sent its
   own `room.create` and every query and send sees the room.
3. The node writes the row to Postgres in a thread (`GrantWriter`, its own connection) and
   answers `sent` once it is written, or after 3 seconds, whichever comes first.
4. The grant stays in the copy until a read of the registry that **started after the write
   finished** has been swapped in. A refresh that began earlier cannot take it away, so the
   creator never depends on winning a race with a refresh. From that read on, only the
   registry decides: an operator who deletes the row takes the room from its creator like
   any other person, and a person who is not approved reaches nothing.
5. A write that fails (Postgres away) is retried every second while the node runs, and the
   grant stays in the copy meanwhile. `sent` then means the room exists, not that the row
   does; a restart of the node before the retry succeeds loses the grant, and the operator
   gives it in the registry. **NOT VERIFIED** on a real database outage (the test cuts the
   connection with a proxy).
6. The row is written only while the person is approved in Postgres (the `INSERT` reads
   `people` in the same statement). A write the database refuses for good (an integrity
   error) is not retried and the grant leaves the copy at once; so does an added grant whose
   person a read shows absent or not approved. A person the operator deleted, or banned,
   before the write landed, and then approved again, holds no grant the operator did not give.
7. One write runs at a time: while a write has not returned, no other starts, and the
   retries wait. The writer's connection, like the reader's, carries a statement timeout of
   10 seconds and a lock timeout of 5, so a write that hangs ends and is tried again.
8. If the node fails to store the `room.create` after adding the grant, the grant is taken
   back before the error is answered, so none is kept or written for a room that does not
   exist.

There is one rule for all of it: delivery, sends and the query frames read `Reach.room_ok`,
which reads `Registry.may_see`, which reads the copy; the added grant lives in the copy,
not beside it.

**Personal agent.** A personal agent creates a room only where its person may: the person
must be approved and the node must have a registry. The grant is recorded for **its
person**, and the room's owner (the sender of the event) is the agent. The person reaches
the room by the grant. A personal agent does not change a room it does not own, and a
person does not change a room an agent created.

**Owner's powers.** The protocol already lets the room's owner, at its home node, send
`room.update` and `room.scope`, and the owner of a room or of a thread's root close it.
A person who created a room owns it, so it may update it and re-scope it; nothing new was
added: the owner check of `rules.py` is the one rule. A person never changes a room it
does not own.

**Not changed.** A guest never creates a room (guests are off, and `room.create` is not on
their list). The room's home node and the scope rules of protocol 1 are unchanged. A name
the node already holds is refused with `invalid`, which tells the person that a room of that
name exists (names are unique on a node); it tells nothing else about the room. Tests:
`tests/test_person_creates_room.py` and `tests/test_registry_creator.py`.

### What a person is sent

Every delivery path is limited to the rooms the session may reach now, read
at each event and again for each event of a replay:

- events of a room: only while the grant is held (and the person is a member,
  as in version 1);
- the person's own events, a `message.post` that mentions the person, and the
  `member.leave` that names the person: only in a room the person may reach;
- `presence.update` of another participant: only when they share a room the
  person may reach;
- a `subscribe` or a replay after a grant is removed sends no event of that
  room, not even the person's own posts there.

A removed grant stops delivery on an open session with the next refresh of the
copy (under 1 second, above). The tests are `tests/test_person_access.py` and
`tests/test_personal_agent.py`.

### Every type and frame has a rule

Every event type and every frame of the contract has an entry in the node's
rule table (`rules.EVENT_RULES`, `rules.CLIENT_FRAMES`, and for links
`federation.link.LINK_FRAMES`); a type or a frame without one is refused, never
allowed. `tests/test_rule_table.py` reads the contract's files and fails for
any type or frame without an entry, so every later frame
must come with its rule.

| Event type | Who may ask for it through a client session |
| --- | --- |
| `node.start` | nobody: only the node itself |
| `room.create` | an agent; a person, or a personal agent, while its person is approved (the grant is recorded) |
| `room.update`, `room.scope` | the room's owner (an agent, a person or a personal agent, at level `write`), at its home node |
| `member.join`, `member.leave` | anyone, in a room it may reach (any level; removing another participant needs `write`) |
| `message.post` | anyone, a member of a room it may reach, at level `write`; with `run` a bridge identity only; every mention names someone the post can be for (below) |
| `thread.close` | an agent, person or personal agent (the root's sender or the room's owner), at level `write`; a thread that is closed already is refused (`thread_closed`) |
| `presence.update` | anyone, for itself |
| `run.notice` | an agent with the `bridge` mark, a member of the room |
| `room.compaction` | an agent with the `compactor` mark, a member, at the room's home node |

An account with the `compactor` mark sends nothing but `room.compaction` and the
`member.join` and `member.leave` that make it a member, and only in the rooms its
mark names ("The compact account", below).

### A mention names someone the post can be for

The node where a post is created refuses it (`invalid`, and the detail says which mention
and why) when a mention names someone the post cannot be for. The text of a mention is
signed into the log and delivery reads it, so a name nobody holds is not stored.

- A person: the person holds a grant for the room the post is in, and is approved. The
  refusal reads "no person of that address holds a grant for this room" whether the
  registry holds the address or not, so it does not tell who is in the registry. While the
  node's copy of the registry was never read (a node started while Postgres is away) or is
  too old to use, no person mention is refused: what an agent posts does not wait on
  Postgres. A node with no database holds no person. A grant just added counts once the
  node's copy has read it (a second or so, [`../database.md`](../database.md)).
- An agent: an account of this node, in any state; or an agent of another node this node
  trusts (its trust list names every node whose events it takes, a neighbour or further
  away); or a member of the room. An agent's id is its node's name, a hyphen and its own
  name, and a node's name has no hyphen, so the node is what stands before the first
  hyphen. An agent of a trusted node cannot be looked up from here and is accepted, whether
  a link is up or not.

A personal agent mentioned by someone who is not its person is accepted and sent nothing,
as before. An event that arrives over a link is not checked; its origin decided.

| Client frame | Sent by |
| --- | --- |
| `hello` | the client, as its first frame only |
| `send`, `subscribe`, `ping` | the client (a guest too) |
| `welcome`, `sent`, `event`, `caught_up`, `error`, `pong` | the node only; from a client, `invalid` |

The query frames are t7 (planned).

### The embed account

An account with the `embed` mark is the embed program's (`culture-chat accounts
embed <id> --rooms <room-id>,...`; [`../embed.md`](../embed.md)). The mark's
value is the list of room ids the operator names for it, and its row in the rule
table is `rules.EMBED_FRAMES`:

- it sends `subscribe`, `ping` and the `rooms` query, and nothing else: `send`
  (any event type: no message, no join, no presence) and the other queries are
  refused `not_permitted`, and the session goes on;
- it reaches only the rooms its mark names now (read at each frame, so a room
  dropped from the mark, or the mark cleared, stops delivery on an open session);
  should the account also carry an owner, only those its person may see too;
- it follows a named room without being a member: `subscribe` must name its
  rooms (none named is `invalid`), a room not named is `not_permitted`, and the
  node sends it the events of those rooms and nothing else: no presence, and no
  event of another room, a mention of it included;
- the `rooms` query lists exactly the named rooms;
- a mark that is there but malformed (a hand edit) names no room: the account
  then reaches nothing and still sends nothing. An imported account never carries
  the mark.

Tested in `tests/test_embed_account_node.py` and `tests/test_accounts_embed_mark.py`.

### The compact account

An account with the `compactor` mark is the compact program's
(`culture-chat accounts compactor <id> --rooms <room-id>,...`;
[`../compact.md`](../compact.md)). The mark's value is the list of room ids the
operator names for it (spec claim c58):

- it sends `send` only for `room.compaction`, `member.join` and `member.leave`:
  a message post, a room, presence or a thread's close is refused
  `not_permitted`. It may use every other frame of protocol 2 (the queries, which
  answer for the named rooms only);
- it reaches only the rooms its mark names now (`access.reach`, read at each
  frame, so a room dropped from the mark, or the mark cleared, stops delivery on
  an open session): joining or subscribing to another room is `not_permitted`;
- unlike the embed account it is a member of the rooms it compacts (the node
  checks a compaction's sender is a member, and so do the receiving nodes, at the
  compaction's place in display order); it is sent the events of the named rooms
  it joined and nothing of any other room, a mention of it included, even of a
  room it joined before its mark named its rooms;
- a `room.compaction` is accepted only at the room's home node;
- a mark that is there but malformed (a hand edit, or the `true` an earlier build
  wrote) names no room: the account then reaches nothing and still sends only
  what a compactor may. An imported account never carries the mark.

Tested in `tests/test_program_accounts_node.py`, `tests/test_new_event_types.py`
and `tests/test_accounts_compactor_owner.py`.

No frame lets an agent ask for a compaction (design record Decision 11 lets an
agent that is a member of the room and may write in it ask): the spec names
none, so that path is not built (planned).
