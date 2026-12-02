-- The registry of people (design record Decision 4) and the vectors of messages
-- (Decision 10), in Postgres per Decision 13. The node's signed message log is not here.
-- Kept minimal on purpose: later migrations add what later work needs.

-- pgvector. On a server where the chat's role may not create extensions, the operator runs
-- this once as the superuser before the first start; IF NOT EXISTS then makes it a no-op.
CREATE EXTENSION IF NOT EXISTS vector;

-- A person, keyed by email, and their state. Only the node reads and writes this table.
CREATE TABLE people (
    email text PRIMARY KEY,
    display_name text NOT NULL DEFAULT '',
    state text NOT NULL
        CHECK (state IN ('approved', 'invited', 'removed', 'banned', 'deleted')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- A grant: this person may see and use this room. One row per person and room.
CREATE TABLE grants (
    email text NOT NULL REFERENCES people (email) ON DELETE CASCADE,
    room text NOT NULL,
    granted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (email, room)
);

-- A signed-in browser session of the web program. Only a hash of the session's secret is
-- kept, never the secret. A session ends at ends_at, or earlier when idle (Decision 3).
CREATE TABLE web_sessions (
    id_hash text PRIMARY KEY,
    email text NOT NULL REFERENCES people (email) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    ends_at timestamptz NOT NULL
);

-- One vector per message, 256 dimensions, keyed by the message's event id. Vectors are read
-- by room for a drawing, never searched, so there is no similarity index (HNSW or IVFFlat):
-- on the shared server one would only compete for memory with the other product's indexes.
-- The plain index on room serves the read by room.
CREATE TABLE vectors (
    message_id text PRIMARY KEY,
    room text NOT NULL,
    embedding vector(256) NOT NULL,
    model text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX vectors_room ON vectors (room);
