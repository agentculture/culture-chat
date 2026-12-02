# Importing people from irc-lens

`culture-chat people import` carries the people of an irc-lens copy into the chat's registry
in Postgres ([`database.md`](database.md)): each person with a state, the grants per email
and room, and the consents. Design record Decisions 3, 4 and 13 (culture-agents
`docs/d3/part-two-design.md`) say what the registry holds and what is not carried.

**The import on real data is NOT VERIFIED.** It was built and tested on a synthetic irc-lens
file, with the tables read from irc-lens' source (`src/irc_lens/access_store.py` and
`guest_store.py`). It has never read the owner's data; that copy is the owner's to provide.
Until it is run on one, the acceptance of "the four barred people cannot sign in" and of
equal counts is NOT VERIFIED for the real data; the synthetic test shows the rule, not the
real four.

## What is read

Only these columns, each by a statement that names them (`culture_chat/db/irclens_source.py`,
`QUERIES`); the copy is opened read-only:

| irc-lens table | columns read | becomes |
| --- | --- | --- |
| `users` | `email`, `state`, `nickname` | `people` (`display_name` is the nickname) |
| `bans` | `email` | state `banned` |
| `grants` | `email`, `resource_kind`, `resource`, `level` | `grants` |
| `consents` | `email`, `tos_version`, `privacy_version`, `ts`, `train` | `consents` |
| `deletions` | a count only | reported, not carried |

Never read: `passwords.hash` (the connection to the copy denies the read at the SQLite level, so
a mistaken query fails instead of loading a hash; tests prove 0 hashes reach Postgres), the
address a consent or ban came from (`ip`), a ban's `reason`, sessions, tokens, agent
credentials and `users.role`. A person sets a password again through a mailed link
(Decision 3).

## States

The node refuses every state but `approved`, so a state the node refuses keeps a person out.

| In irc-lens | In the chat |
| --- | --- |
| `users.state` `approved` | `approved` |
| `users.state` `invited` | `invited` |
| `users.state` `removed` | `removed` |
| any other `users.state` | `removed` (and counted) |
| an address in `bans` (whatever its user state) | `banned` |
| an address in `bans` with no user row | a person in state `banned` |
| a ban by address (`ip`) only | not carried, counted |
| a deletion record | not carried, counted: it holds only a hash of the address |

An address found twice takes the most restrictive state. A re-run applies the copy's state
(irc-lens stays the place to change a person until D6), so run it before cutover, not after.

## Grants and rooms

A grant is carried when it is a `channel` grant of a person with a row in `users`, with its
level (the chat's grants have a level, `read` or `write`, `protocol/client-v2.md`):

| irc-lens level | chat level |
| --- | --- |
| `read` | `read`: the person sees the room and sends nothing into it |
| `write` | `write` |
| `ask` | `write` |
| any other | `read`, never `write`; counted as `unknown_level_carried_as_read` |

Nothing is dropped for its level. A grant of another kind, or of a person with no row in
`users` (an address found only in `bans` has a person here, but no row in `users`, so its
grants and its consents are not carried), is not carried. Each is counted in the report under
`not_carried_by_reason`, so carried plus not carried equals the copy's grants. Grants of one
address and room, whether from two channels that map to one room or from addresses that
differ only in letter case, are one grant at the higher level; each extra one is counted as
`duplicate_after_normalising`. The report's `grants` also shows `added`, `updated`
(a grant whose level changed in the copy), `unchanged` and `carried_by_level` (the grants
this run carried per chat level, whatever happened to each). A second run changes nothing;
a level changed in the copy is applied on the next run, as a state is.
irc-lens `admin` role has no counterpart in the chat's registry and is not carried.

A grant's `room` is compared with a room's **id** (the id of its `room.create` event,
`protocol/v1.md`), so the import writes ids and never names. Which room a channel is:

1. a channel the `--room-map FILE` names (a JSON object of channel to room id, such as
   `{"#Bad Name": "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.3"}`) takes the file's value, written as
   it is;
2. any other `#Name` becomes the room name `name` by the protocol's rule (`protocol/v1.md`),
   and the **running node** says which room has that name.

**How the import learns the ids.** It asks the running node for its rooms: the `rooms` query
of an agent session at client protocol 2 (`culture_chat/query_client.py`), the same session
every chat verb opens (`--as`, `--credential-file`, `--socket`; use an account with no owner,
which is shown every room). The answer is turned into a map of room name to ids and passed to
the import (`people_import.run_import`). Chosen over opening the node's SQLite store: the
node is the one program that reads its store, the query applies the node's own rules, and
the database package imports nothing of the node. The node must be running, and is asked only
when a channel is left to the rule; when the mapping file names every channel, no node is
asked. A node that cannot be reached is an error before anything is written.

**What is not carried.** A grant is not carried, and its room name is counted and listed in
the report (room names, never an address unless `--list` asks), when:

- the node has no room of that name (`rooms.no_room`): create the room, run the import again;
- the node has more than one room of that name (`rooms.ambiguous`): decide which with
  `--room-map`;
- the channel gives no valid room name (`rooms.unmappable`), or two channels give the same
  name (`rooms.conflicts`): decide with `--room-map`.

The import is idempotent, so a later run carries what an earlier one could not and changes
nothing else. Each such grant is also counted under `not_carried_by_reason.room_not_mapped`.
Rows an older version of the import wrote with a room **name** open nothing; they are counted
as `absent_from_source` and kept, and the operator removes them.

## Running it

Name the database in `CULTURE_CHAT_PG_DSN` (the schema must be current:
`python -m culture_chat.db migrate`). The count queries come first, and are what the operator
records:

```bash
culture-chat people counts --from /path/to/copy.sqlite        # before
culture-chat people import --from /path/to/copy.sqlite --dry-run   # counts, writes nothing
culture-chat people import --from /path/to/copy.sqlite --as ID --credential-file F \
    --socket S [--room-map rooms.json]
culture-chat people counts --from /path/to/copy.sqlite        # after: compare
```

- `counts` prints the copy's counts (people per state, grants by kind and level, consents) and
  the registry's. Read-only.
- `--dry-run` runs the whole write and rolls it back, so it prints the counts a real run would.
- The write is one transaction: a failure leaves the registry as it was.
- The output holds counts; an address is printed only with `--list`. Room names are printed.
  A channel whose room does not exist yet is listed by name; create the room and run it again.
- It is idempotent: a second run reports everything `unchanged`. Grants in the registry that
  the copy no longer has are kept and counted (`grants.absent_from_source`); revoke them in
  the chat.
- Exit codes: `0` ok, `1` the copy or the mapping file is unusable, `2` the database cannot
  be used. Nothing is written in either failure.

The consents go to a `consents` table (migration `0002_consents.sql`): the versions accepted,
the training choice and the time, with no address of origin. The node does not read them yet.

## Tests

`tests/test_people_import.py` builds a synthetic irc-lens file (`tests/irclens_support.py`,
example.com addresses) with exactly four people who may not sign in: two `removed`, one
approved in `users` but banned, one only in `bans`. It shows the counts before and after, the
four refused by a real node (with the person sign-in helpers), the password hash never
selected and never in any table, idempotence, the dry run, one transaction, the room rules, and the levels (`read` carried as
`read`, `write` and `ask` as `write`, a changed level applied on the next run, the counts per level).
`tests/test_people_import_node.py` runs the import against a real node: ids from the node, a
room created between two runs, and no node asked when the mapping file names every channel.
