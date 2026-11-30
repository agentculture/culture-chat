"""The node's durable store: log, ids, clock, cursors and current state.

No network code. Every write is one SQLite transaction in WAL mode with
``synchronous=FULL``; ``append`` returns only after COMMIT, so a caller that
acknowledges or forwards an event after ``append`` never shows anyone an event
this node could forget, even across ``kill -9``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal, NamedTuple

from . import clock as hlc_rules
from .ids import NODE_RE, content_digest, new_epoch, order_key, parse_id, raw_json
from .projection import apply_event, pkey
from .schema import DDL, PROJECTION_TABLES, SCHEMA_VERSION

_PAGE = 500


class StoredEvent(NamedTuple):
    position: int
    event: dict[str, Any]


class Cursor(NamedTuple):
    """The last position of a neighbour's log processed, and the id of the event there."""

    neighbour: str
    position: int
    event_id: str


class AppendResult(NamedTuple):
    status: Literal["stored", "duplicate", "conflict"]
    position: int  # the position of the event held under this id
    skewed: bool = False


def _now_ms() -> int:
    return int(time.time() * 1000)


class Store:
    """One node's store. Opening it draws a fresh epoch; see :attr:`epoch`."""

    def __init__(self, path: str | Path, node: str, *, now: Callable[[], int] = _now_ms):
        if not NODE_RE.match(node):
            raise ValueError(f"not a node name: {node!r}")
        self.node = node
        self.path = Path(path)
        self._now = now
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        self._conn = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False, timeout=5.0
        )
        try:
            self._setup()
        except BaseException:
            self._conn.close()
            raise

    # -- open and close ---------------------------------------------------

    def _setup(self) -> None:
        c = self._conn
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=FULL")
        c.row_factory = sqlite3.Row
        self._begin()
        try:
            for stmt in DDL.split(";\n"):
                if stmt.strip():
                    c.execute(stmt)
            version = int(self._meta("schema_version", str(SCHEMA_VERSION)))
            if version != SCHEMA_VERSION:
                raise ValueError(f"store schema version {version} is not {SCHEMA_VERSION}")
            self._set_meta("schema_version", str(SCHEMA_VERSION))
            held = self._meta("node", self.node)
            if held != self.node:
                raise ValueError(f"store belongs to node {held!r}, not {self.node!r}")
            self._set_meta("node", self.node)
            now = self._now()
            self.epoch = self._draw_epoch(now)
            c.execute("INSERT INTO epochs (epoch, opened_ms) VALUES (?, ?)", (self.epoch, now))
            row = c.execute("SELECT wall_ms, logical FROM clock").fetchone()
            if row is None:  # a store without a stored clock: begin at the largest hlc held
                row = c.execute(
                    "SELECT COALESCE(MAX(json_extract(raw,'$.hlc.wall_ms')), 0) AS wall_ms, 0 "
                    "AS logical FROM log"
                ).fetchone()
                if row["wall_ms"]:
                    row = c.execute(
                        "SELECT json_extract(raw,'$.hlc.wall_ms') AS wall_ms, "
                        "json_extract(raw,'$.hlc.logical') AS logical FROM log "
                        "ORDER BY wall_ms DESC, logical DESC LIMIT 1"
                    ).fetchone()
            self._clock = (int(row["wall_ms"]), int(row["logical"]))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        self._seq = 0

    def _draw_epoch(self, now: int) -> str:
        while True:
            epoch = new_epoch(now)
            if not self._conn.execute("SELECT 1 FROM epochs WHERE epoch = ?", (epoch,)).fetchone():
                return epoch

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def pragma(self, name: str) -> Any:
        """The value of one SQLite pragma (for diagnosis and tests)."""
        return self._conn.execute(f"PRAGMA {name}").fetchone()[0]

    def backup(self, dest: str | Path) -> None:
        """Write a consistent copy of the store to ``dest`` (SQLite's online backup)."""
        with self._lock:
            target = sqlite3.connect(dest)
            try:
                self._conn.backup(target)
            finally:
                target.close()

    # -- small helpers ------------------------------------------------------

    def _begin(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _meta(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def _set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, args).fetchone()

    # -- ids and the clock --------------------------------------------------

    def next_id(self) -> str:
        """The next event id of this node: ``<node>.<epoch>.<seq>``, seq 1 first in an epoch.

        The first id of every epoch belongs to the ``node.start`` event.
        """
        with self._lock:
            self._seq += 1
            return f"{self.node}.{self.epoch}.{self._seq}"

    @property
    def hlc(self) -> dict[str, int]:
        """The clock's last value (read back from disk at open)."""
        return {"wall_ms": self._clock[0], "logical": self._clock[1]}

    def next_hlc(self, now_ms: int | None = None) -> dict[str, int]:
        """The reading for an event this node creates now; the clock moves on at once."""
        with self._lock:
            self._clock = hlc_rules.tick(self._clock, self._now() if now_ms is None else now_ms)
            return self.hlc

    # -- writing --------------------------------------------------------------

    def recognise(self, event: dict[str, Any]) -> Literal["new", "same", "conflict"]:
        """Whether an event's id is new, held with the same content, or held with other content."""
        parse_id(event.get("id"))
        row = self._one("SELECT digest FROM log WHERE id = ?", (event["id"],))
        if row is None:
            return "new"
        return "same" if row["digest"] == content_digest(event) else "conflict"

    def append(
        self,
        event: dict[str, Any],
        *,
        cursor: Cursor | None = None,
        now_ms: int | None = None,
    ) -> AppendResult:
        """Store an event durably, once per id. Returns after COMMIT.

        ``same`` content under a held id is a ``duplicate``; different content is a
        ``conflict`` (the first is kept, an audit row is written). ``cursor``, when
        given, is written in the same transaction, whatever the status. The caller
        validates and verifies the event; this checks only what storage needs.
        """
        pid = parse_id(event.get("id") if isinstance(event, dict) else None)
        if not isinstance(event.get("type"), str) or not isinstance(event.get("hlc"), dict):
            raise ValueError("an event needs type and hlc")
        digest, okey = content_digest(event), order_key(event)
        now = self._now() if now_ms is None else now_ms
        with self._lock:
            self._begin()
            try:
                held = self._conn.execute(
                    "SELECT position, digest FROM log WHERE id = ?", (event["id"],)
                ).fetchone()
                skewed = False
                if held is None:
                    data = event.get("data") or {}
                    thread = data.get("thread") if event["type"] == "message.post" else None
                    position = self._conn.execute(
                        "INSERT INTO log (id, digest, type, room, thread, okey, raw) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            event["id"],
                            digest,
                            event["type"],
                            event.get("room"),
                            thread,
                            okey,
                            raw_json(event),
                        ),
                    ).lastrowid
                    apply_event(self._conn, event)
                    seen = (event["hlc"]["wall_ms"], event["hlc"]["logical"])
                    horizon = max(now, seen[0]) if pid.node == self.node else now
                    new_clock, skewed = hlc_rules.merge(self._clock, seen, horizon)
                    self._conn.execute(
                        "INSERT INTO clock (only, wall_ms, logical) VALUES (1, ?, ?) "
                        "ON CONFLICT (only) DO UPDATE SET wall_ms = excluded.wall_ms, "
                        "logical = excluded.logical",
                        new_clock,
                    )
                    status = "stored"
                else:
                    position = held["position"]
                    status = "duplicate" if held["digest"] == digest else "conflict"
                    if status == "conflict":
                        self._conn.execute(
                            "INSERT INTO audit (id, kept_digest, offered_digest, seen_ms) "
                            "VALUES (?, ?, ?, ?)",
                            (event["id"], held["digest"], digest, now),
                        )
                if cursor is not None:
                    self._write_cursor(cursor)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            if status == "stored":
                self._clock = new_clock
            return AppendResult(status, position, skewed)

    def _write_cursor(self, cursor: Cursor) -> None:
        self._conn.execute(
            "INSERT INTO cursors (neighbour, position, event_id) VALUES (?, ?, ?) "
            "ON CONFLICT (neighbour) DO UPDATE SET position = excluded.position, "
            "event_id = excluded.event_id",
            tuple(cursor),
        )

    def set_cursor(self, cursor: Cursor) -> None:
        """Record a neighbour's cursor alone (for an event refused and so not stored)."""
        with self._lock:
            self._begin()
            try:
                self._write_cursor(cursor)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def rebuild_projections(self) -> None:
        """Drop and recompute rooms, threads, members and presence from the log."""
        with self._lock:
            self._begin()
            try:
                for table in PROJECTION_TABLES:
                    self._conn.execute(f"DELETE FROM {table}")  # nosec B608
                for row in self._conn.execute("SELECT raw FROM log ORDER BY position").fetchall():
                    apply_event(self._conn, json.loads(row["raw"]))
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    # -- reading the log ------------------------------------------------------

    @staticmethod
    def _stored(row: sqlite3.Row) -> StoredEvent:
        return StoredEvent(row["position"], json.loads(row["raw"]))

    def get(self, event_id: str) -> StoredEvent | None:
        row = self._one("SELECT position, raw FROM log WHERE id = ?", (event_id,))
        return self._stored(row) if row else None

    def last_position(self) -> int:
        row = self._one("SELECT COALESCE(MAX(position), 0) AS p FROM log")
        return row["p"]

    def id_at(self, position: int) -> str | None:
        """The id of the event at a position, to check a neighbour's cursor against."""
        row = self._one("SELECT id FROM log WHERE position = ?", (position,))
        return row["id"] if row else None

    def iter_log(self, after: int = 0, upto: int | None = None) -> Iterator[StoredEvent]:
        """Events in log order with position > ``after`` and <= ``upto`` (default: the end)."""
        last = self.last_position() if upto is None else upto
        while after < last:
            rows = self._all(
                "SELECT position, raw FROM log WHERE position > ? AND position <= ? "
                "ORDER BY position LIMIT ?",
                (after, last, _PAGE),
            )
            if not rows:
                return
            for row in rows:
                yield self._stored(row)
            after = rows[-1]["position"]

    def room_events(
        self,
        room: str,
        *,
        types: list[str] | None = None,
        thread: str | None = None,
        after: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """A room's events in display order, optionally after the event id ``after``."""
        sql, args = "SELECT raw FROM log WHERE room = ?", [room]
        if types:
            sql += f" AND type IN ({','.join('?' * len(types))})"
            args += types
        if thread:
            sql += " AND thread = ?"
            args.append(thread)
        if after:
            held = self._one("SELECT okey FROM log WHERE id = ?", (after,))
            if held is None:
                raise KeyError(after)
            sql += " AND okey > ?"
            args.append(held["okey"])
        sql += " ORDER BY okey" + (" LIMIT ?" if limit else "")
        if limit:
            args.append(limit)
        return [json.loads(r["raw"]) for r in self._all(sql, tuple(args))]

    def audit(self) -> list[dict[str, Any]]:
        """Conflicts seen: an id offered a second time with different content."""
        return [dict(r) for r in self._all("SELECT * FROM audit ORDER BY n")]

    def cursor(self, neighbour: str) -> Cursor | None:
        row = self._one("SELECT * FROM cursors WHERE neighbour = ?", (neighbour,))
        return Cursor(row["neighbour"], row["position"], row["event_id"]) if row else None

    # -- current state --------------------------------------------------------

    def _room(self, row: sqlite3.Row) -> dict[str, Any]:
        room = {
            "id": row["id"],
            "name": row["name"],
            "home": row["home"],
            "owner": json.loads(row["owner"]),
            "irc_channel": row["irc_channel"],
            "title": None,
            "topic": None,
            "archived": False,
        }
        for f in self._all("SELECT field, value FROM room_fields WHERE room = ?", (row["id"],)):
            room[f["field"]] = json.loads(f["value"])
        return room

    def rooms(self) -> list[dict[str, Any]]:
        """Every room held, in display order of its ``room.create``."""
        return [self._room(r) for r in self._all("SELECT * FROM rooms ORDER BY okey")]

    def room(self, room_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM rooms WHERE id = ?", (room_id,))
        return self._room(row) if row else None

    def room_by_name(self, name: str) -> dict[str, Any] | None:
        """The room a name resolves to: the earliest ``room.create`` in display order."""
        row = self._one("SELECT * FROM rooms WHERE name = ? ORDER BY okey LIMIT 1", (name,))
        return self._room(row) if row else None

    def members(self, room_id: str) -> list[dict[str, Any]]:
        """Participants whose latest join or leave in display order is a join."""
        rows = self._all(
            "SELECT participant, state FROM members WHERE room = ? ORDER BY participant",
            (room_id,),
        )
        return [{"participant": json.loads(r["participant"]), "state": r["state"]} for r in rows]

    def thread(self, thread_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM threads WHERE id = ?", (thread_id,))
        return dict(row) if row else None

    def presence(self, participant: dict[str, Any] | None = None) -> Any:
        """Last known presence: one participant's (or ``None``), or every participant's."""

        def shape(r: sqlite3.Row) -> dict[str, Any]:
            return {
                "participant": json.loads(r["participant"]),
                "state": r["state"],
                "status": r["status"],
                "event": r["event_id"],
            }

        if participant is not None:
            row = self._one("SELECT * FROM presence WHERE participant = ?", (pkey(participant),))
            return shape(row) if row else None
        return [shape(r) for r in self._all("SELECT * FROM presence ORDER BY participant")]
