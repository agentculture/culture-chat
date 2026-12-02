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
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, NamedTuple

from . import clock as hlc_rules
from .ids import NODE_RE, content_digest, new_epoch, order_key, parse_id, raw_json
from .linkstate import LinkState
from .projection import apply_event
from .queries import StoreQueries
from .reads import Cursor
from .schema import DDL, PROJECTION_TABLES, SCHEMA_VERSION

REQUEST_KEEP_MS = 24 * 3600 * 1000
_MEMBER_TYPES = ("member.join", "member.leave")


class AppendResult(NamedTuple):
    status: Literal["stored", "duplicate", "conflict"]
    position: int  # the position of the event held under this id
    skewed: bool = False


def _now_ms() -> int:
    return int(time.time() * 1000)


class Store(LinkState, StoreQueries):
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
        request: tuple[str, str] | None = None,
        now_ms: int | None = None,
    ) -> AppendResult:
        """Store an event durably, once per id. Returns after COMMIT.

        ``same`` content under a held id is a ``duplicate``; different content is a
        ``conflict`` (the first is kept, an audit row is written). ``cursor``, when
        given, is written in the same transaction, whatever the status. ``request``,
        (participant key, request key), is kept with a stored event for 24 hours
        (:meth:`request_id`). The caller validates and verifies the event; this
        checks only what storage needs.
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
                    position, skewed, new_clock = self._insert(
                        event, digest, okey, pid, now, request
                    )
                    status = "stored"
                else:
                    position, status = self._seen_again(event, held, digest, now)
                if cursor is not None:
                    self._write_cursor(cursor)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            if status == "stored":
                self._clock = new_clock
                if event["type"] in _MEMBER_TYPES and isinstance(event.get("room"), str):
                    self._reload_room_members(event["room"])
            return AppendResult(status, position, skewed)

    def _insert(
        self,
        event: dict[str, Any],
        digest: str,
        okey: str,
        pid: Any,
        now: int,
        request: tuple[str, str] | None,
    ) -> tuple[int, bool, tuple[int, int]]:
        """Write a new event, its projection, the clock and the request, inside the transaction.

        Returns the position, whether the clock was skewed, and the new clock (the caller
        adopts it only after COMMIT).
        """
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
        if request is not None:
            self._write_request(request, event["id"], now)
        return position, skewed, new_clock

    def _seen_again(
        self, event: dict[str, Any], held: Any, digest: str, now: int
    ) -> tuple[int, str]:
        """An id already held: its position and ``duplicate``, or ``conflict`` (audited)."""
        status = "duplicate" if held["digest"] == digest else "conflict"
        if status == "conflict":
            self._conn.execute(
                "INSERT INTO audit (id, kept_digest, offered_digest, seen_ms) VALUES (?, ?, ?, ?)",
                (event["id"], held["digest"], digest, now),
            )
        return held["position"], status

    def _write_cursor(self, cursor: Cursor) -> None:
        self._conn.execute(
            "INSERT INTO cursors (neighbour, position, event_id) VALUES (?, ?, ?) "
            "ON CONFLICT (neighbour) DO UPDATE SET position = excluded.position, "
            "event_id = excluded.event_id",
            tuple(cursor),
        )

    def _write_request(self, request: tuple[str, str], event_id: str, now: int) -> None:
        self._conn.execute("DELETE FROM requests WHERE created_ms <= ?", (now - REQUEST_KEEP_MS,))
        self._conn.execute(
            "INSERT INTO requests (participant, request, event_id, created_ms) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (participant, request) DO UPDATE SET "
            "event_id = excluded.event_id, created_ms = excluded.created_ms",
            (request[0], request[1], event_id, now),
        )

    def request_id(
        self, participant: str, request: str, *, now_ms: int | None = None
    ) -> str | None:
        """The id of the event a participant's request key created in the last 24 hours."""
        now = self._now() if now_ms is None else now_ms
        row = self._one(
            "SELECT event_id FROM requests WHERE participant = ? AND request = ? "
            "AND created_ms > ?",
            (participant, request, now - REQUEST_KEEP_MS),
        )
        return row["event_id"] if row else None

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
            finally:
                self._members = None  # read again from the projection at the next use
