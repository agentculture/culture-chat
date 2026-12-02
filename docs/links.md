# Links between nodes

Status: built in `culture_chat/federation/`, **off by default**. The tests run
on one host, with several node processes on loopback; the links were then run on
3 real machines (one x86_64, two aarch64) with the released 0.12.0, and the
record is culture-agents `docs/d3/part-one-acceptance.md`. This is the link
protocol of [`docs/protocol/v1.md`](protocol/v1.md) ("The link protocol",
"Transport", "Containment belongs to the room", "The replay range after a
dropped link"). What the acceptance on real machines measured and what stays
NOT VERIFIED is under "Not done and NOT VERIFIED" below.

## What it does

- **Off unless configured.** A node runs links when `culture-chat server run`
  gets `--listen <ip>:<port>` (or `$CULTURE_CHAT_LINK_LISTEN`), or when
  `peers.json` names a node to dial. A host name is refused, so nothing
  resolves a name.
- **Authenticated both ways by key.** TLS 1.3 only, no session tickets. Each
  node presents a self-signed certificate made from its Ed25519 node key
  (`node.key`). The certificate is the same at every start (every field is
  fixed and Ed25519 signatures are deterministic), so a trust entry stays valid.
  Each side trusts exactly the certificates in its own `trust.json`. A peer
  whose certificate is not in the list fails the handshake, and no frame is
  read. A `hello` that names another node than the one the trust list gives
  the key gets `bye` with `policy`.
- **The trust list is read again** whenever the file changes, so `links
  admit` and `links revoke` take effect without a restart. The node checks
  the file every **1 second** (`TRUST_CHECK_EVERY`), and also at each new
  connection, each event received and each event about to be sent. A change
  is a different modification time or a different size. A list that gives
  one name to two keys, or one key to two names, is refused. An invalid list
  stops the node at start.
- **Revoking cuts a live link.** When a node leaves the list, or its entry
  now holds another certificate than the one its link presented, the link is
  closed with `bye` `policy` (detail `revoked: …`) within about a second.
  Nothing more is sent over it: before each event is sent, the peer's
  certificate is checked against the list as it is on disk then, and the
  forward rule sends nothing to a node the list does not hold. Its next
  connection fails the TLS handshake. If the list becomes invalid while the
  node runs, every link is closed the same way and every peer is refused
  until it is fixed.
- **Admitting an origin brings back its refused events, across a restart
  too.** An event whose origin is not in the list is refused with
  `unknown_origin` and the cursor moves past it. The node writes to its store
  (table `link_rewind`, design record Decision 8), per neighbour and origin,
  the neighbour's cursor before the first such refusal. When the list gains
  that origin, the node moves its cursor for each such neighbour back to the
  earliest point, on disk and never forward, drops the points, and closes the
  link to it with `bye` `policy`; the next link's `resume` names that earlier
  cursor (or none, for the whole log), so the neighbour replays from there;
  duplicates are dropped. Because the points and the moved cursor are on
  disk, a node restarted in between still replays, and an origin admitted
  while the node was stopped is replayed when it starts (the first read of the
  trust list at start counts as a gain of every node in it). This uses only
  `resume`: the protocol's `resync` frame is sent by the replaying side, so
  the receiver cannot ask for it. Bound: at most 256 origins per neighbour
  (`MAX_REWIND_ORIGINS`, `store/linkstate.py`), on disk and in memory; a
  neighbour that names more unknown origins gets no point for the rest, so
  their events are not replayed when they are admitted (a stated limit).
- **Every event is checked at every node**, in the protocol's order:
  `invalid`, `too_large`, `unknown_origin`, `bad_signature`,
  `sender_not_of_origin`, duplicate or `conflict`, `unknown_room`,
  `out_of_scope`, `not_home`, `not_permitted`. The signature is checked
  against the origin's key from this node's own trust list, whichever
  neighbour sent the event. An event that passes enters the node through
  `Node.commit(event, cursor=)`, which stores it and the neighbour's cursor in
  one transaction and only then delivers it.
- **A duplicate** (same id, same content) is stored and delivered once,
  acknowledged, and not refused. A second, different event under a held id is
  refused with `conflict`; the first is kept, and the store writes its own
  audit row.
- **Every refusal is counted and audited.** One JSON line per refusal in
  `refusals.jsonl` (time, peer, code, event id, origin, detail), fsynced
  before the `refuse` frame goes out. The counts by code are in
  `links-status.json`; `culture-chat links refusals` reads both.
- **Containment.** An event of a room is sent only to a neighbour inside the
  room's current scope. A node outside a room's scope, an event whose origin
  is outside it, or an event relayed by a neighbour outside it, is refused
  with `out_of_scope`.
- **Frames outside the contract end the link, not the node.** An `event`
  frame is checked against `contract/link.json` (so a `position` over
  2^53 − 1 is a protocol error), as is an `ack`. A bad event inside a valid
  frame is refused with `invalid` and the link stays up. Any exception while
  a frame is handled is logged and the link is closed with `bye`
  `protocol_error`; the listener and every dial loop carry on, and a dial
  loop dials again after its backoff.
- **One path for replay and live events.** On `resume`, a node replays its
  log from the event after the neighbour's cursor up to its last position at
  that moment, sends `caught_up`, then follows its log live. A cursor whose
  position it does not have, or whose id differs, gets `resync` and the whole
  log. Every event is read from the durable log, so nothing is sent before it
  is stored. An event is not sent back over the connection it arrived on; a
  new connection starts afresh, so a restored neighbour receives its own lost
  events back.
- **Flow and liveness.** At most 1,024 unacknowledged events per link; `ping`
  every 15 seconds; a link silent for 45 seconds is closed; dialling backs off
  from 1 to 60 seconds. When two nodes dial each other at once, the link
  dialled by the node whose name sorts first is kept; a newer link from the
  same dialler replaces an older one.
- **Bounds on what a peer can make a node hold.** At most **32** accepted
  connections may be in the TLS handshake or the `hello` exchange at once
  (`MAX_PENDING`); one more is closed at once, before any byte is read. The
  sender waits for the transport after each event. Acks, refuses and pongs
  are written without waiting, so a link whose write buffer passes **4 MiB**
  (`MAX_WRITE_BUFFER`, a neighbour that has stopped reading) is closed
  without a `bye`.
- **The peers file is read again** every second too. A node added (`links
  dial`) is dialled; a node removed (`links forget`) is no longer dialled,
  and a link this node dialled to it is closed with `bye` `policy` (a link
  the other node dialled stays up while the trust list holds it). A changed
  address replaces the dialling. A node started with neither `--listen` nor
  a peer to dial runs no links, and needs a restart to start them. An invalid
  peers file stops the node at start; while it runs, the peers read before
  are kept and the error is logged.

## Files in the state directory

| File | Kept by | Holds |
| --- | --- | --- |
| `trust.json` | the operator (`links admit`, `links revoke`) | `[{"node", "cert"}]`, every node whose links and events are accepted |
| `peers.json` | the operator (`links dial`, `links forget`) | `[{"node", "address"}]`, the nodes this node dials |
| `link.crt` | the node, at start | its certificate (PEM), public |
| `refusals.jsonl` | the node | one audit line per refused event |
| `links-status.json` | the node | live links, refusal counts, clock skew count |

`culture-chat links cert` prints the entry another node's trust list needs,
with the SHA-256 fingerprint to compare by eye.

Stated limits found while installing on real machines:

- `links cert` needs `--node` on a machine with no culture `server.yaml`; the
  other `links` verbs do not take it.
- `links status` lists no links in text mode; `--json` lists them.
- The link listener binds one address at start. If that address is not up yet
  at boot, the unit fails and systemd starts it again (not exercised).

## Tests

All run real node processes on loopback (`tests/federation_support.py`); a
rogue peer (`tests/federation_rogue.py`) speaks the link protocol by hand
with a key both nodes trust.

| Acceptance criterion | Test |
| --- | --- |
| In a line A-B-C a message from A is stored on C once with the same id | `test_federation_relay.py::test_in_a_line_a_message_from_a_is_stored_on_c_once_with_the_same_id` |
| In a triangle an event from two neighbours is stored and delivered once | `test_federation_relay.py::test_in_a_triangle_an_event_from_two_neighbours_is_stored_and_delivered_once` |
| A restricted to A and B: B accepts, C never stores (line and triangle) | `test_federation_containment.py::test_a_room_scoped_to_a_and_b_never_reaches_c[line]`, `[triangle]`; and `test_c_refuses_a_scoped_room_and_its_message_when_offered_anyway` |
| A forged origin is refused by B and by C, counted and audited | `test_federation_forgery.py::test_an_event_claiming_origin_a_that_a_did_not_send_is_refused_by_b_and_c` |
| A cut link, 50 messages, one node killed and restarted: all 50 once, one order | `test_federation_recovery.py::test_a_cut_link_with_50_messages_and_a_killed_node_loses_nothing_and_orders_alike` |
| A node restored from an earlier copy sends; both peers store and deliver | `test_federation_recovery.py::test_a_node_restored_from_an_earlier_copy_sends_and_both_peers_store_and_deliver` |
| The trace context that leaves A arrives at C | `test_federation_relay.py::test_the_trace_context_that_leaves_a_is_the_one_that_arrives_at_c` |
| A revoked neighbour is cut within the stated time and gets no new event | `test_federation_revoke.py::test_a_revoked_neighbour_is_cut_within_the_stated_time_and_gets_no_new_event` |
| An invalid trust list closes every link | `test_federation_revoke.py::test_an_invalid_trust_list_closes_every_link` |
| Admitting an origin brings back its events refused before | `test_federation_revoke.py::test_admitting_an_origin_brings_back_its_events_refused_before` |
| A position over the maximum is a protocol error; the dialling side dials again | `test_federation_bad_frames.py` |
| An event relayed by a neighbour outside the room's scope is refused | `test_federation_bad_frames.py::test_an_event_relayed_by_a_neighbour_outside_the_rooms_scope_is_refused` |
| Connections over the handshake cap are closed at once | `test_federation_bad_frames.py::test_connections_beyond_the_cap_on_pending_handshakes_are_closed_at_once` |
| `links dial` and `links forget` take effect without a restart | `test_federation_files.py` |

The signatures in these tests are real: each node and the rogue make an
Ed25519 key at test time. The fixtures in `contract/` still carry placeholder
signatures and are not used here.

## Choices made where the protocol is silent

These are the smallest behaviours that met the acceptance criteria. The owner
should confirm or change each one. Neither `docs/protocol/v1.md` nor
`contract/` was changed.

1. **The trust list holds certificates** (`{"node", "cert"}`, as in the
   culture-agents fleet), and the public key that checks event signatures is
   read out of the certificate. Certificates are deterministic so an entry
   survives restarts.
2. **`cryptography` is imported by `federation/certs.py`** as well as
   `server/keys.py`, to make and read X.509 certificates. It is the same
   approved dependency; `keys.py`'s docstring still says it is the only
   importer.
3. **A received event's origin is checked against the scope at the event's
   place in display order** (the latest `room.scope` held before it, else the
   `room.create`; design record Decision 7). This node and the relaying
   neighbour are checked against the room's scope as this node holds it now,
   and a `room.scope` against the scope before it or the one it sets, so a
   node added back accepts it. Delivery and reads do not filter by scope: the
   display rule for events whose origin left a scope ("A node shows an event
   only if its origin was in scope at the event's place") is not built
   (planned).
4. **`room.create` is checked against its own scope**: a node outside it
   refuses it with `out_of_scope`, and so does a node that receives a listed
   scope without the home node, except during a `scope_added` replay (5).
5. **A node added to a room's scope later is given the room's history**
   (design record Decision 7, `federation/replay.py`). A neighbour inside the
   scope whose link sends the added node the `room.scope` that adds it, without
   having sent it the room's `room.create` on that connection, waits for every
   ack, sends `resync` `scope_added` and replays the room from its log (the
   creation first, up to that `room.scope`). A neighbour whose ordinary pass
   reaches such a creation first (the added node was stopped when the scope
   changed) sends `resync` `scope_added` just before it, before each such
   creation. That frame opens a pass for one room, the one whose `room.create`
   comes next on the connection; the pass ends when the room is admitted or the
   connection ends (`Link.opened`). While it is open the added node keeps
   aside (table `scope_held`: not in the log, never delivered) what it would
   refuse only for not holding that room yet; any other room's events are
   refused as before. When a `room.scope` signed by the room's home node and
   sent by its owner admits it, it stores the creation and those `room.scope`
   events and judges the rest in display order, each at its place: a bridge's
   `member.join` before its `run.notice`, its later `member.leave` after it.
   Kept events survive a restart and are judged again at start. Bounds: at
   most 100,000 kept in all; the events one neighbour relayed at most 100,000
   divided by the number of nodes in the trust list (`replay.neighbour_cap`);
   a kept event no `room.scope` admitted within 24 hours is dropped, at start
   and every minute (table `scope_held_since`; the neighbour replays the room
   again on the next connection that adds the node). Each kept event costs one
   indexed lookup and counts held in memory, however many are kept, and the
   admission reads them a page at a time and gives the event loop back every
   100 events or 50 milliseconds, so a large room does not silence the links
   (`tests/test_scope_replay_bounds.py`). The reader of the link that brought
   the admitting `room.scope` reads its next frame only after the admission. Limits: a node of 0.12 sends no
   `resync` `scope_added`, so a node that reaches the room only through a 0.12
   neighbour does not get its history, and a 0.12 node added to a scope keeps
   refusing the room (`tests/test_release_link.py`); a node added back to a
   room it held may first refuse (and audit) the room's newer events streamed
   before the `room.scope`, which the replay then sends again.
6. **Narrowing a link per room is not built and is not planned** (design
   record Decision 8, owner's answer 11): the protocol text that promised it
   is removed. An operator refuses a neighbour (`links forget`) or an origin
   (`links revoke`). The refusal code `refused_by_policy` stays in the
   contract, unused.
7. **An event is not sent back over the connection it arrived on.** This is
   tracked per connection rather than per neighbour, so a neighbour that
   restarts receives its own events back on replay (protocol: "A restored
   node's own lost events come back to it this way too").
8. **A `refuse` is followed by an `ack`** for the same position, since the
   refused event is processed. The cursor moves past a refused event (an
   `unknown_origin` refusal is replayed once its origin is admitted, see
   above).
9. **Refusal counts are cumulative across restarts.** They are counted from
   `refusals.jsonl`, which is never truncated by the node. It is read one
   line at a time at start, so it is never held in memory whole, but it
   grows without bound and the count at start takes longer as it grows
   (stated limit; rotate it by hand while the node is stopped).
10. **Port 0 is refused** in an address, including `--listen`.
11. **Link status goes to a file** (`links-status.json`), because the client
    protocol is closed and has no frame for it. `links status` reads it and
    reports `running: false` when the node that wrote it is gone.

12. **Run output from another node is trusted as the origin vouches for it.** A
    post marked as run output is refused at the node where it is created unless
    its sender is a bridge identity of that node ([the bridge](bridge.md)). A
    receiving node does not repeat the check: it cannot see the origin's
    accounts file, and under version 1 the origin is trusted for its own
    participants. It stores a run-marked message that passes the link checks
    (signature, sender of the origin, scope), and this is a stated limit. There
    is no cross-node registry of bridge identities. The same holds for the two
    types only a marked account sends, `run.notice` (the bridge mark) and
    `room.compaction` (the compactor mark): a receiving node takes the mark on
    the origin's word, and refuses what no origin could have created, a sender
    that is not an agent or was not a member of the room at the event's place
    in display order (its latest `member.join` or `member.leave` held before the
    event is a join; `not_permitted`), and a compaction from a node that is not the room's home
    (`not_home`) (`culture_chat/federation/checks.py`). A node of 0.12 does not
    know these types: it stores and forwards them and sends them to no client
    (`tests/test_release_new_types.py` runs the released code).

## Not done and NOT VERIFIED

- **Measured on 3 real machines** (one x86_64, two aarch64, stub harness;
  culture-agents `docs/d3/part-one-acceptance.md`): 100 messages through a
  middle node stored once with the same ids; containment by a room's scope; a
  closed link and replay of 50 messages; a triangle; a node killed during a
  partition. The three clocks were in step (`clock_skew` 0).
- **NOT VERIFIED:** a real cut of the network (a firewall rule or an unplugged
  cable; only a link closed from one side was tested, with `links forget` and
  `links dial`), restart after a reboot, more than 100 messages in a batch,
  any measure of throughput or delay, and clocks far apart between machines.
- **The 45-second silence and the 1,024-event window** are built, but no test
  waits 45 seconds or fills the window. The 4 MiB write-buffer bound is tested
  only against a stand-in transport, not a real neighbour that stops reading.
- **The 60-second backoff ceiling** is built, but no test waits for it.
- **The display rule for events from a removed origin** is not built (choice
  3), and per-room narrowing of a link is not planned (choice 6).
- **The scope replay was run across real node processes on one host**
  (`tests/test_federation_scope_added.py`: two nodes, a line of three through
  a relay, a triangle, a node stopped when it was added) and against the
  released 0.12.3 (`tests/test_release_link.py`). NOT VERIFIED on real
  machines, and not measured on a large room.
