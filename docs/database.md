# The chat's Postgres database

Design record Decision 13 (culture-agents `docs/d3/part-two-design.md`, approved by
the owner on 2026-12-02) puts the registry of people, grants and web sessions, and the
vectors of messages, in Postgres with pgvector. The node's signed message log stays in
its own store (`culture_chat/store/`) and is not here.

**What is built today:** the database access package `culture_chat/db/`, its
migrations, the program `python -m culture_chat.db`, the node's read of people and
grants, the database roles of the web and embed programs (below), and the tests below.
The web program keeps its browser sessions in `web_sessions` and reads `vectors` for the
drawing ([`web.md`](web.md)); the embed program writes `vectors` ([`embed.md`](embed.md)).
The compact program ([`compact.md`](compact.md)) does not touch the database: it reads
and writes only through the node, so it has no role. The status and doctor
reports are built ([`service.md`](service.md)): Postgres is reported as the node last saw it,
never by a connection of their own.

## The node

A node started with `CULTURE_CHAT_PG_DSN` (in a service, from `<state>/db.env`, which
`service install --database` names) connects to the database, applies the migrations
under the advisory lock on its first connection, and then reads `people` and `grants`
every 0.25 seconds into an in-memory copy (`culture_chat/db/registry.py`, read in a thread
of its own; `culture_chat/server/registry.py` holds the copy). It never calls Postgres on
its event loop. The node's one write is the grant of a room's creator, `GrantWriter` in the same
module, in a thread of its own and over its own connection
([`protocol/client-v2.md`](protocol/client-v2.md), "A person creates a room"). What it decides from the copy, and what happens while Postgres cannot be
read (open person sessions go on for at most 10 minutes, new ones are refused, agents and
links are not affected), is in [`protocol/client-v2.md`](protocol/client-v2.md). A failure
is logged once, as one line without the address or password, and again when the database
answers. A node started without the variable never loads psycopg and refuses every
person, saying it has no database.

## The dependency

`psycopg` with its `binary` and `pool` extras (`psycopg-binary`, `psycopg-pool`) is a
runtime dependency, an exact pin in `pyproject.toml`, approved by the owner on
2026-12-02. With `cryptography` (approved 2026-11-30) these are the two runtime
dependencies; `tests/test_boundaries.py` names both and fails on a third.

Only `culture_chat/db/connect.py` imports psycopg. The client (`culture_chat/client.py`),
the CLI (`culture_chat/cli/`) and the accounts module (`culture_chat/server/accounts.py`)
never load it: a test imports them in a fresh process and finds no psycopg module.

## The schema and its migrations

- The schema is made and changed only by the numbered SQL files in
  `culture_chat/db/migrations/` (`NNNN_name.sql`, from 0000, no gaps). Each applied file
  is a row in `schema_version`.
- `migrate()` applies the missing files in the caller's transaction under a
  transaction-level advisory lock, so two programs started at once against one database
  create the schema once: the second waits, re-reads `schema_version`, and applies
  nothing.
- A database whose schema is newer than the files this release ships is refused with a
  message that says so (`SchemaError`), never used until a missing column fails. So is a
  history that differs from the shipped files. `require_current()` is the check for a
  program that does not migrate: it also refuses a schema that is missing or older.
- `0001_registry_and_vectors.sql` holds the tables later work builds on:
  - `people`: a person keyed by email, with a state (`approved`, `invited`, `removed`,
    `banned` or `deleted`);
  - `grants`: one row per person and room, with its `level` (`read` or `write`);
  - `web_sessions`: a browser session of the web program, kept as a hash of its secret
    with its end time;
  - `vectors`: one 256-dimension vector per message id, with its room and model. There
    is no similarity index (HNSW or IVFFlat): vectors are read by room for a drawing,
    never searched, and on the shared server such an index would compete for memory. A
    plain index on room serves the read by room.
- `0003_grant_level.sql` adds `grants.level`, `read` or `write` (a check constraint, not
  null, default `write`, so every grant that existed keeps what it allowed). `read` sees a room and
  sends nothing into it (`protocol/client-v2.md`, "A grant's level"). The node reads it with
  the rest of the registry; a change of level reaches open sessions within one refresh.
- `0004_lowercase_email.sql` adds a check that every email in `people` and `grants` is
  lowercase (`people_email_lowercase`, `grants_email_lowercase`). See "Emails are lowercase"
  below for what it does on a database that already holds one that is not.
- `0002_consents.sql` adds `consents`: the terms and privacy versions a person accepted, the
  training choice and the time, written by the import ([`people-import.md`](people-import.md)).
- `0005_program_roles.sql` creates the group roles `<database>_web` and `<database>_embed`
  (named after the chat's database) when they are missing, refuses them when they hold more
  than a group role may, records them in `program_roles`, gives them their rights, and takes
  CONNECT on the database from `PUBLIC` (next section).
- The first migration runs `CREATE EXTENSION IF NOT EXISTS vector`. Where the chat's
  role may not create extensions, the operator runs that statement once as the
  superuser in the chat's database before the first start.

## The programs' roles

Only the node reads people and grants (design record Decision 4). The two other programs that
touch the database connect as roles of their own, so neither can read the registry around the
node's access check (culture-agents spec 2026-12-02, the security lens on Decisions 4 and 10).
Roles belong to the whole Postgres server, not to one database, so each carries the name of
the chat's database (`<database>` below; for a database named `chat`, `chat_web` and
`chat_embed`), and `program_roles` records which is which:

| Role (group, `NOLOGIN`) | May | May not |
| --- | --- | --- |
| `<database>_web` | connect to the chat's database; read `vectors`; read, insert, update and delete `web_sessions`; read `schema_version` and `program_roles` | read or change `people`, `grants`, `consents`; write `vectors`; connect to another chat database |
| `<database>_embed` | connect to the chat's database; insert into `vectors` and read its `message_id` column; read `schema_version` and `program_roles` | read a vector's numbers, update or delete one; read anything else; connect to another chat database |

Migration 0005 also:

- revokes every right of `PUBLIC` on the chat's tables, and any right the two roles held on
  them before;
- revokes CONNECT on the database from `PUBLIC` and grants it to the role that migrates (the
  chat's role, `db.env`) and the two program roles; the database's owner keeps its own. So a
  login made for one chat database's web program cannot connect to another chat database on
  the same server, nor read its `web_sessions` or `vectors`. The migration stops when CONNECT
  could not be taken from `PUBLIC` (the role that migrates must own the database);
- revokes CREATE on the schema `public` from `PUBLIC` (Postgres 14 and older grant it);
- refuses a database name longer than 57 bytes (the roles' names would not fit in Postgres's 63).

The node keeps the role that owns the schema and migrates it (`db.env`). The web program still
cannot tell by itself whether a person may see a room: it gives a room's vectors only for the
messages the person's own node session returned ([`web.md`](web.md), "The drawing").

**Postgres version.** Postgres 14 or newer: migration 0005 refuses an older server. The suite
runs on Postgres 17 only; 14 to 16 are NOT VERIFIED.

**A role that already exists.** The migration creates the two group roles when they are
missing. A role of that name that already exists is used only when it is a plain group role:
not a superuser, no `BYPASSRLS`, `CREATEROLE`, `CREATEDB` or `REPLICATION`, no `LOGIN`, and a
member of no other role (directly or indirectly, for example of `pg_read_all_data` or of the
chat's own role). Otherwise the migration stops with a message naming the role and what it
holds, changes nothing (the role included) and applies nothing; the operator takes those
rights away, or drops the role, as the superuser, and starts the node again. Where the chat's
role may not create roles, the migration stops with a message naming the role; run once as the
superuser, then start the node again:

```sql
CREATE ROLE "<database>_web" NOLOGIN;
CREATE ROLE "<database>_embed" NOLOGIN;
```

**The logins.** The operator makes one login role per program and gives it its group, for
example `CREATE ROLE <web login> LOGIN PASSWORD '...' IN ROLE "<database>_web"`, and writes that
role's address and password as `CULTURE_CHAT_PG_DSN` into the program's own environment file:
`<state>/web.env` for the web program, `<state>/embed.env` for the embed program (mode 0600,
never a unit, a command line or a tracked file; [`service.md`](service.md)). Neither program
migrates: each refuses a schema it does not know.

**Checked at each start.** Each program checks the role it connects as, every time it opens a
connection (`culture_chat/db/connect.py`, `check_program_role`): it refuses to start (exit 2)
when that role is a superuser or holds `BYPASSRLS`, `CREATEROLE`, `CREATEDB` or `REPLICATION`,
is a member (directly or indirectly) of any role but its group, or can read any column of
`people`, `grants` or `consents`. So a right given after the migration, to the login or to the
group, is caught at the next start.

**A copy or a restore under another name** keeps the roles of the database it came from:
`program_roles` and the tables' rights name them, and the copy's CONNECT is `PUBLIC`'s again
(Postgres does not copy a database's own rights). Restore into a database of the same name, or
run as its owner `REVOKE CONNECT ON DATABASE <copy> FROM PUBLIC` and grant CONNECT to the chat's
role and the two roles `program_roles` names.

**Known limit: the web role can learn whether an email is a person.** `web_sessions.email`
refers to `people` (a foreign key, `ON DELETE CASCADE`), and the web role may insert into
`web_sessions`: an insert for an email that is not in `people` fails with a foreign-key
violation, one that is succeeds. So the web role can test whether an email has a row in
`people` (rows of removed or banned people included), without reading the table. The web
program itself writes a session only after the node approved that person's sign-in, so it
learns a person exists only then; a login of the web role used by hand could test any email.
The foreign key stays: it is what ends a person's sessions when the person's row is deleted,
and dropping it would make the node own that cleanup.

`tests/test_db_roles.py` connects as a login role of each group: the web role is refused on
people, grants and consents, the embed role on everything but writing vectors.
`tests/test_db_roles_separation.py`: two chat databases on one server (the web and embed
logins of one are refused on the other), each wider role that already exists refused and left
unchanged, `PUBLIC` without CONNECT or CREATE, and each program refusing to start as a role that
can read people, is a member of another role, or is a superuser.
**NOT VERIFIED:** the roles on the real machine's Postgres (whether the chat's role there may
create roles, and owns the database, was not checked).

## Emails are lowercase

The node compares emails in lowercase. Two rows that differ only in case would name one
person twice, and which of them decided that person's state (approved or banned) would depend
on the order the rows were read in. So:

- **Migration 0004** refuses, from then on, any row of `people` or `grants` whose email is not
  lowercase (a check constraint on each). Every writer of culture-chat already lowercases.
- **A database that already holds such a row is not changed.** The migration fails, nothing of
  it is applied (the runner's transaction rolls back), and the node logs one line such as
  `migration 0004_lowercase_email: 2 row(s) of people and 1 row(s) of grants have an email
  that is not lowercase; fix them by hand ...`; until it is fixed the node cannot read the
  registry and refuses every person (agents are not affected). Rows are never merged or
  deleted by the migration, because only the operator can say which of two spellings holds
  the right state and grants. To fix it, find them with
  `SELECT email, state FROM people WHERE email <> lower(email)` (and the same on `grants`).
  For each, decide which state is right, make sure a lowercase row of that person exists in
  `people` with it, point the rows of `grants`, `web_sessions` and `consents` that should stay
  at the lowercase email (their foreign keys do not follow an update of `people.email`), and
  delete the other spelling. Then start the node again.
- **The node's copy** skips any row whose email is not lowercase (a database the migration
  has not reached) and logs the number of such rows once, without the addresses: that
  spelling decides nothing. Should two rows still name one person with different states, the
  more restrictive wins (`approved`, `invited`, `removed`, `deleted`, `banned`, in that
  order; an unknown state is the most restrictive).

## The node's connections

The node keeps two connections: one reads the registry, one writes a creator's grant. Each
carries `statement_timeout` (10 seconds) and `lock_timeout` (5 seconds), set by
`culture_chat/db/connect.py` (`limit_waits`) once the connection is open (for the reader, after
the migrations, which may wait for another program's). A read or a write that would hang fails
instead; the reader opens a new connection on its next read, and the writer is tried again by
the node, which never starts a second write while one is running. A write the database
refuses for good (an integrity error, `GrantRefused`) is not tried again. The grant is written
only while the person is approved, in one statement (`INSERT ... SELECT ... FROM people`).

## The program

```bash
CULTURE_CHAT_PG_DSN=... uv run python -m culture_chat.db migrate   # create or update the schema
CULTURE_CHAT_PG_DSN=... uv run python -m culture_chat.db check     # is it the one this release knows?
```

`CULTURE_CHAT_PG_DSN` names the database (in a service it will come from a file of
mode 0600, never a command line or a tracked file; planned). Exit codes follow the CLI
contract: `0` ok, `1` usage error, `2` the database cannot be used (the variable unset,
no answer, or a schema this release cannot use). Errors go to stderr as one line, never
a traceback, and never print the connection string.

## Backup and restore

```bash
CULTURE_CHAT_PG_DSN=... culture-chat database backup --to /safe/place/chat-2026-12-02.dump
CULTURE_CHAT_PG_DSN=<an empty database> culture-chat database restore --from /safe/place/chat-2026-12-02.dump
```

- `backup` writes a custom-format `pg_dump` of the chat's database only (the server's other
  databases and roles are not in it) to a **new** file of mode 0600. It refuses a path inside a
  git checkout and a path that exists, and removes a partial file when the tool fails. The dump
  holds people's addresses: keep it outside every repository and name its path in no tracked
  file.
- `restore` loads a dump in one transaction into a database that has **no tables**, and refuses
  any other. Create the empty database first (with the `vector` extension available to the
  role); it prints the counts of people, grants and consents read back, to compare with the
  counts taken before the backup (`culture-chat people counts` prints the registry's).
- The password goes to `pg_dump` and `pg_restore` in `PGPASSWORD`, never on their command line,
  and no message holds an address or a password.
- **Tools.** The commands need `pg_dump` and `pg_restore` of PostgreSQL 17. A host without them
  fails at once with a message that says how to run them, in the Postgres container
  (the way culture-library's `docs/operations/backup.md` does):

  ```bash
  culture-chat database backup --to /safe/place/chat.dump \
      --pg-dump 'docker exec -i <postgres-container> pg_dump' \
      --tool-dsn 'host=127.0.0.1 port=5432 user=<role> dbname=<database>'
  ```

  `--tool-dsn` is the address as the container sees it. If it holds a password, the command
  strips it from the address and, for a `docker exec` or `podman exec` command, adds
  `-e PGPASSWORD` right after `exec`: the variable is passed by name, so the client hands the
  container its own value and the password is never on a command line. (Without that flag the
  container's tool would not see the variable at all.) Without a password in `--tool-dsn`, use a
  role the container trusts locally.
- A failed tool is reported by a fixed message for the failures it can name (password refused,
  no entry for the client, connection refused, host not found, timeout, role or database
  missing, version mismatch, permission, object exists) and by a generic one otherwise. The
  tool's own text is never shown, because libpq's messages name the host, address, port and
  user. A tool that is not installed or cannot be run exits 2; every other refusal exits 1.
- **NOT VERIFIED:** a dump restored into an empty database **on the real machine**. The test
  below dumps and restores on the throwaway test container only.

## Tests

Every test run needs a Postgres 17 with pgvector. The suite reads its address from
`CULTURE_CHAT_TEST_PG_DSN`; its role must be allowed to `CREATE DATABASE`. With the
variable unset, or no server answering, pytest stops before collection with one error
naming the variable. No test is skipped for lack of a database.

Locally, `scripts/test-postgres.py` starts a throwaway `pgvector/pgvector:pg17`
container, runs pytest against it with your arguments, and removes it when pytest
ends:

```bash
uv run python scripts/test-postgres.py -n auto
uv run python scripts/test-postgres.py tests/test_db_program.py -v
```

The container has a name of its own (`culture-chat-test-pg-<random>`), publishes only
on 127.0.0.1 on a port Docker picks free, uses trust authentication (there is no
password) and runs with durability off. It touches no other container. To use a server
you started yourself, set `CULTURE_CHAT_TEST_PG_DSN` and run `uv run pytest -n auto` as
usual; `culture.yaml`'s gate needs the same variable.

In CI, the `test` jobs of `tests.yml` and `publish.yml` run a `pgvector/pgvector:pg17`
service container and set the variable; `tests/test_pg_required.py` fails if a job that
runs pytest lacks either.

Isolation (`tests/pg_support.py`, `tests/conftest.py`):

- the controller process builds one migrated template database per run;
- each xdist worker clones it into its own database (`pg_dsn`) and drops it at the end;
- `pg_conn` gives a test that worker's database with its tables emptied (the migration
  ledger is kept);
- `fresh_db` gives a test an empty database of its own, for the migration tests.

`tests/test_db_backup.py` dumps a filled database and restores it into an empty one, then
compares people, grants and consents. It needs `pg_dump` and `pg_restore`: on PATH, else in the
throwaway container that `scripts/test-postgres.py` names in `CULTURE_CHAT_TEST_PG_CONTAINER`.
With neither, the test **fails** saying NOT VERIFIED; it is never skipped.

A crashed run against a server you keep can leave `culture_chat_test_*` databases
behind; drop them by hand. The throwaway container takes them with it.
