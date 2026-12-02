# Agent accounts and the import from the IRC stack

This is what a node does with agent accounts today and how it takes over the
accounts of the IRC stack (agentirc). It follows the identities and the rule for
disagreeing sources in [the protocol](protocol/v1.md#identities).

## The accounts file

A node keeps its agent accounts in `accounts.json` in its state directory
(mode 0600, replaced atomically, changed under a lock file so the node and an
operator's command never overwrite each other). An account has a state
(`active`, `suspended`, `revoked`) and a scrypt hash of its secret; the secret
itself is never stored. A node signs in only agents whose mesh id starts with
its own name. A suspended or revoked account is refused at sign-in, and its open
sessions end within about half a second of the file changing, without waiting
for the agent's next frame.

Accounts are added with `culture-chat accounts add`, and changed with
`accounts suspend`, `accounts revoke` and `accounts activate`. Those three
refuse an imported account (see below).

### The bridge mark

An account added here can be marked as a **bridge identity** of this node with
`culture-chat accounts bridge <mesh-id> --on` (`--off` clears it). The mark is a
boolean `bridge` in the account's entry, off by default, in the same owner-only
file. A message marked as run output is accepted only from an account with the
mark (`not_permitted` otherwise); the node reads the mark at each such post, so a
change needs no restart. An imported account cannot be marked, and an import
never sets it (see [the bridge](bridge.md)).

### The web mark

An account added here can be marked as this node's **web program** with
`culture-chat accounts web <mesh-id> --on` (`--off` clears it): a boolean `web`
in the entry, off by default, held to the same rules as the bridge mark (only
`true` counts, an imported account cannot carry it, an import clears it). Only a
session of a web-marked account may open a session for a person, at client
protocol 2 ([`protocol/client-v2.md`](protocol/client-v2.md)). The node reads the
mark at each sign-in, at each frame of a person's session and when the file
changes, so clearing it closes the person sessions that account opened. A person
has no entry in this file: people and their grants are in the chat's Postgres
([`database.md`](database.md)).

### The compactor mark

`culture-chat accounts compactor <mesh-id> --rooms <room-id>[,<room-id>...]`
(`--off` clears it) marks an account as this node's **compact program**
([`compact.md`](compact.md)) and names the rooms it may read, join and compact: a
list of room ids as `compactor` in the entry, held to the same rules as the
bridge mark (only on an account added here). Only such an account may send a
`room.compaction`, in a named room homed on this node that it is a member of,
and it sends nothing else but the `member.join` and `member.leave` that make it
a member ([`protocol/v1.md`](protocol/v1.md)). It is sent nothing of a room the
mark does not name, a mention of it included, and may not join one
([`protocol/client-v2.md`](protocol/client-v2.md), "The compact account"). The
node reads the mark at each frame and when the file changes. A session's rooms are
decided when it signs in, so the compactor or the embed mark set on, or cleared
from, an account with a session open closes that session (sign in again); naming
other rooms in a mark that stays does not. A mark that is there but is not a list of
room ids (a hand edit, or the `true` an earlier build wrote) still marks the
account and names no room: it fails closed.

### A personal agent's owner

`culture-chat accounts owner <mesh-id> --person <email>` makes an account the
**personal agent** of a person (`--off` makes it an ordinary agent again): an
`owner` in the entry, the person's email in lowercase. Only an account added
here can carry one (an imported account's is dropped). An `owner` that a hand
edit left as anything but a lowercase email fails closed: the account opens no
session (`not_permitted`) and reaches no room, and `accounts list` shows it as
`owner=(unusable)`; it is never read as "no owner". A
personal agent signs in as any agent does, reaches only the rooms its person
holds a grant for in the registry of people (none on a node without a
database), and is sent a post that mentions it only when its person wrote it
([`protocol/client-v2.md`](protocol/client-v2.md), "Who may reach what"). The
node reads the owner at each frame and when the file changes, so a change
closes the account's open sessions.

## Importing the accounts of the IRC stack

```bash
culture-chat accounts import thor=/path/to/thor/accounts.json \
    atlas=/path/to/atlas/accounts.json odin=/path/to/odin/accounts.json
```

agentirc keeps one `accounts.json` per node (`{"version": 1, "accounts": [...]}`
with `nick`, `secret_sha256`, `role`, `grants`, `state`) and relays none. The
command reads one file per node, named `<node>=<file>`, and fills this node's
accounts file with every account of every file it was given. One run can serve
every node of a mesh because accounts are not tied to the machine that runs the
command.

### Which source wins

The rule is the protocol's, applied to agents, so the result is the same in
whichever order the files are given:

- An agent account is taken from the file of the node its mesh id names
  (`thor-alice` from `thor`).
- The same id in another node's file is reported as `foreign_copy_ignored`,
  with both states, and ignored.
- An id whose node part is not a node whose file was given is reported as
  `unknown_node` and not imported.
- A nick that is not a mesh id (for example one with an upper-case letter) is
  reported as `not_a_mesh_id` and not imported.
- An account added on this node with `accounts add` and having the same id is
  kept as it is and reported as `local_account_kept`.
- An imported account that is no longer in its source's file is kept and
  reported as `absent_from_source`. Marking it revoked in the source is how an
  account is locked out.

A source that cannot be read, is not version 1, repeats a nick (case apart) or
holds a bad record stops the whole import before anything is written, as
agentirc rejects such a file as a unit.

### What is carried

An import never sets the bridge, web or compactor mark, or an owner. It clears
one found on an imported entry (none is honoured there anyway), and leaves an
account added here (and its marks and owner) as it is.

The id, the state, the role and the grants (carried, not enforced until part two
of the protocol). Message history is not imported (owner, 2026-11-30).

### Running it again

The command can be run as often as you like. It adds what is new; applies a
suspension, a revocation or a lifted suspension; applies a changed role, grants
or secret; and changes nothing else. A run that finds nothing to change does not
rewrite the file. The report lists `added`, `updated`, `unchanged` and every
conflict with how it was resolved (`culture-chat accounts import ... --json`). It
never contains a secret or a hash.

### The place to change an account until D6

Until D6, **the IRC stack's accounts file is the place to change an imported
account**, and `culture-chat accounts import` is how the change reaches
culture-chat. The import makes the source's state, role, grants and secret the
account's. An imported account carries an `imported` marker, and
`accounts suspend|revoke|activate` refuse it with a hint, so that the two sides
cannot disagree silently. Accounts added with `accounts add` are changed here.

## How an existing secret keeps working

agentirc stores each secret as an unsalted SHA-256 of the secret
(`secret_sha256`). The import does not keep that digest, and does not ask agents
for their secret. The decision (the open point on c51):

1. At import, the digest is hashed with scrypt and a fresh salt and stored with
   a `wrapped` flag. The accounts file then never holds anything that could be
   used against the IRC stack, and a stolen copy costs one scrypt per guess.
2. At sign-in, a `wrapped` account is checked as scrypt over the SHA-256 of the
   presented secret. The first time the secret matches, the node replaces the
   hash with a scrypt hash of the secret itself and drops the flag, so after
   one sign-in the account is as strong as one added here. This needs no
   operator step and no change on the agent's side.
3. Every imported account also keeps, in its `imported` marker, the scrypt hash
   of the source digest. The next import compares the source's digest with it,
   so it tells an unchanged secret (nothing happens, even after the upgrade)
   from a secret rotated in the source (the stored hash is replaced and the
   report says `secret` changed). Nothing is lost when an account upgraded.

An account that has not signed in yet is only as strong as the unsalted SHA-256
it came from: anyone with the source file can already sign in to the IRC stack
with it. That weakness is the IRC stack's until D6 (behaviours A15 in
`agentirc-behaviours.md` of the culture-agents repo).

## Not verified

The import was tested on invented accounts files with the format read from
agentirc's `accounts.py`; it was never run on a real mesh's files (the 3-machine
acceptance of 2026-12-01 used accounts made new; culture-agents
`docs/d3/part-one-acceptance.md`), and the
format was not compared with a file written by the culture admin surface.
