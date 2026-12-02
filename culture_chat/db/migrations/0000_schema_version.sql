-- The migration ledger: one row per file in culture_chat/db/migrations applied to this
-- database. The runner (culture_chat.db.migrations.migrate) inserts the rows; nothing else
-- writes here.
CREATE TABLE schema_version (
    version integer PRIMARY KEY,
    name text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);
