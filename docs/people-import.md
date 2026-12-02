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

A grant is carried when it is a `channel` grant at level `write` or `ask`. The chat's grant has
no level, so a `read` grant is **not carried** (carrying it would let the person send); nor is
a grant of another kind, or of a person with no row in `users`. Each is counted in the report
under `not_carried_by_reason`, so carried plus not carried equals the copy's grants.
irc-lens `admin` role has no counterpart in the chat's registry and is not carried.

The room of a grant is made by the protocol's rule (`protocol/v1.md`): `#Name` becomes `name`.
A channel that gives no valid room name, and two channels that give the same name, are
reported (`rooms.unmappable`, `rooms.conflicts`) and their grants are not carried until the
operator decides: `--room-map FILE`, a JSON object of channel to room value, such as
`{"#Bad Name": "bad-name"}`, overrides the rule for the channels it names, and its value is
written as it is.

**Open question for the owner.** A grant's `room` is compared with a room's **id** (the id of
its `room.create` event, `protocol/v1.md`), and ids exist only once the node has created the
rooms. The default mapping writes the room's **name**, so a grant made by name opens nothing
until the owner decides how rooms are created and how grants reach their ids: the mapping file
can carry the id once it is known, or a later step can resolve names to ids. Nothing guesses
this silently; the import carries the name and says so.

## Running it

Name the database in `CULTURE_CHAT_PG_DSN` (the schema must be current:
`python -m culture_chat.db migrate`). The count queries come first, and are what the operator
records:

```bash
culture-chat people counts --from /path/to/copy.sqlite        # before
culture-chat people import --from /path/to/copy.sqlite --dry-run   # counts, writes nothing
culture-chat people import --from /path/to/copy.sqlite [--room-map rooms.json]
culture-chat people counts --from /path/to/copy.sqlite        # after: compare
```

- `counts` prints the copy's counts (people per state, grants by kind and level, consents) and
  the registry's. Read-only.
- `--dry-run` runs the whole write and rolls it back, so it prints the counts a real run would.
- The write is one transaction: a failure leaves the registry as it was.
- The output holds counts; an address is printed only with `--list`. Room names are printed.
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
selected and never in any table, idempotence, the dry run, one transaction, and the room rules.
