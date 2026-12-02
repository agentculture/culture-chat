# The chat's Postgres database

Design record Decision 13 (culture-agents `docs/d3/part-two-design.md`, approved by
the owner on 2026-12-02) puts the registry of people, grants and web sessions, and the
vectors of messages, in Postgres with pgvector. The node's signed message log stays in
its own store (`culture_chat/store/`) and is not here.

**What is built today:** the database access package `culture_chat/db/`, its
migrations, the program `python -m culture_chat.db`, the node's read of people and
grants, and the tests below. The web program keeps its browser sessions in `web_sessions` only ([`web.md`](web.md)).
**Not built yet (planned):** the embed and compact
programs do not exist; the database roles per program and the status and doctor reports
are later work.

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
- `0002_consents.sql` adds `consents`: the terms and privacy versions a person accepted, the
  training choice and the time, written by the import ([`people-import.md`](people-import.md)).
- The first migration runs `CREATE EXTENSION IF NOT EXISTS vector`. Where the chat's
  role may not create extensions, the operator runs that statement once as the
  superuser in the chat's database before the first start.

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
