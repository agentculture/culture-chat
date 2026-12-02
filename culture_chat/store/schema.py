"""The SQLite schema of the node store."""

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS epochs (
    epoch TEXT PRIMARY KEY, opened_ms INTEGER NOT NULL
);
-- The log: every event this node stored, in the order it stored them.
CREATE TABLE IF NOT EXISTS log (
    position INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    digest TEXT NOT NULL,
    type TEXT NOT NULL,
    room TEXT,
    thread TEXT,
    okey TEXT NOT NULL,
    raw TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS log_room_order ON log (room, okey);
CREATE INDEX IF NOT EXISTS log_thread_order ON log (thread, okey) WHERE thread IS NOT NULL;
-- Thread roots (client protocol 2, the `threads` query): a message with no thread of its own.
CREATE INDEX IF NOT EXISTS log_roots ON log (room, okey)
    WHERE type = 'message.post' AND thread IS NULL;
-- One row: the hybrid logical clock's last adopted value.
CREATE TABLE IF NOT EXISTS clock (
    only INTEGER PRIMARY KEY CHECK (only = 1),
    wall_ms INTEGER NOT NULL, logical INTEGER NOT NULL
);
-- Per neighbour: the last position of that neighbour's log processed.
CREATE TABLE IF NOT EXISTS cursors (
    neighbour TEXT PRIMARY KEY, position INTEGER NOT NULL, event_id TEXT NOT NULL
);
-- A second, different event offered under an id already held.
CREATE TABLE IF NOT EXISTS audit (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL, kept_digest TEXT NOT NULL, offered_digest TEXT NOT NULL,
    seen_ms INTEGER NOT NULL
);
-- A client's idempotency key (protocol "The client protocol"): kept 24 hours, per
-- participant, written in the same transaction as the event it created.
CREATE TABLE IF NOT EXISTS requests (
    participant TEXT NOT NULL, request TEXT NOT NULL, event_id TEXT NOT NULL,
    created_ms INTEGER NOT NULL, PRIMARY KEY (participant, request)
);
-- Added in D3 part two (only added: 0.12 opens a store that has them and ignores them).
-- Per neighbour and origin: where that neighbour's log stood before the first event of the
-- origin this node refused as unknown_origin (NULL: from its beginning). Taken, and the
-- neighbour's cursor moved back to it, when the trust list gains the origin (Decision 8).
CREATE TABLE IF NOT EXISTS link_rewind (
    neighbour TEXT NOT NULL, origin TEXT NOT NULL, position INTEGER, event_id TEXT,
    PRIMARY KEY (neighbour, origin)
);
-- Events of a room replayed to this node before a room.scope admitted it (Decision 7):
-- kept aside, never in the log and never delivered, until that room.scope is judged.
CREATE TABLE IF NOT EXISTS scope_held (
    id TEXT PRIMARY KEY, room TEXT NOT NULL, via TEXT NOT NULL, okey TEXT NOT NULL,
    raw TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scope_held_room ON scope_held (room, okey);
-- A room's kept room.scope events, read when a room.scope may admit this node.
CREATE INDEX IF NOT EXISTS scope_held_scopes ON scope_held (room, okey)
    WHERE json_extract(raw, '$.type') = 'room.scope';
-- When each kept event was kept: a kept event not admitted within a stated age is dropped.
CREATE TABLE IF NOT EXISTS scope_held_since (
    id TEXT PRIMARY KEY, kept_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS scope_held_by_age ON scope_held_since (kept_ms);
-- A room's room.scope events in display order: the scope at a place (federation checks).
CREATE INDEX IF NOT EXISTS log_scopes ON log (room, okey) WHERE type = 'room.scope';
-- A room's joins and leaves in display order: membership at a place (federation checks).
CREATE INDEX IF NOT EXISTS log_members ON log (room, okey)
    WHERE type IN ('member.join', 'member.leave');
-- A room's compactions in display order: the last one of each room (status and doctor read it).
CREATE INDEX IF NOT EXISTS log_compactions ON log (room, okey) WHERE type = 'room.compaction';
-- Projections: rebuilt from the log by Store.rebuild_projections.
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, home TEXT NOT NULL, owner TEXT NOT NULL,
    irc_channel TEXT, okey TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rooms_by_name ON rooms (name, okey);
-- Rooms in display order of their room.create: the `rooms` query's pages.
CREATE INDEX IF NOT EXISTS rooms_by_okey ON rooms (okey);
-- title, topic, archived and scope: the value set latest in display order wins.
CREATE TABLE IF NOT EXISTS room_fields (
    room TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL, okey TEXT NOT NULL,
    PRIMARY KEY (room, field)
);
CREATE TABLE IF NOT EXISTS members (
    room TEXT NOT NULL, participant TEXT NOT NULL, state TEXT NOT NULL, okey TEXT NOT NULL,
    PRIMARY KEY (room, participant)
);
CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY, room TEXT NOT NULL, replies INTEGER NOT NULL DEFAULT 0,
    closed_okey TEXT, closed_event TEXT, closed_reason TEXT
);
CREATE INDEX IF NOT EXISTS threads_by_room ON threads (room);
CREATE TABLE IF NOT EXISTS presence (
    participant TEXT PRIMARY KEY, state TEXT NOT NULL, status TEXT, event_id TEXT NOT NULL,
    okey TEXT NOT NULL
);
"""

PROJECTION_TABLES = ("rooms", "room_fields", "members", "threads", "presence")
