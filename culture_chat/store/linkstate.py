"""What the links keep on disk beside the log (design record Decisions 7 and 8).

- **Rewind points** (``link_rewind``): per neighbour and origin, where the neighbour's log
  stood before the first event of that origin this node refused as ``unknown_origin``. When
  the trust list gains the origin, :meth:`LinkState.take_rewinds` moves the neighbour's cursor
  back to the earliest such point in one transaction, so the next link replays from there,
  whether the node was restarted in between or not.
- **Kept events** (``scope_held``): events of a room replayed to this node before a
  ``room.scope`` admitted it. They are not in the log and never delivered; the federation
  judges them once the room's home node admits this node (``federation/replay.py``).

Both tables were added in D3 part two; the schema version stays 1.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from typing import Any

from .ids import order_key, raw_json
from .reads import Cursor, StoredEvent


class LinkState:
    """Methods of :class:`~culture_chat.store.store.Store` for the links' own state."""

    _lock: threading.RLock
    _conn: sqlite3.Connection

    def _begin(self) -> None:  # pragma: no cover - the store's own
        raise NotImplementedError

    def _write_cursor(self, cursor: Cursor) -> None:  # pragma: no cover - the store's own
        raise NotImplementedError

    def _write(self, sql_args: list[tuple[str, tuple]]) -> None:
        with self._lock:
            self._begin()
            try:
                for sql, args in sql_args:
                    self._conn.execute(sql, args)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    # -- rewind points ------------------------------------------------------------

    def note_rewind(self, neighbour: str, origin: str, before: Cursor | None) -> None:
        """Keep where ``neighbour``'s log stood before its first event of ``origin`` that was
        refused (``None``: before anything of it). Only the first point per pair is kept."""
        position, event_id = (before.position, before.event_id) if before else (None, None)
        self._write(
            [
                (
                    "INSERT OR IGNORE INTO link_rewind (neighbour, origin, position, event_id) "
                    "VALUES (?, ?, ?, ?)",
                    (neighbour, origin, position, event_id),
                )
            ]
        )

    def rewinds(self) -> dict[str, dict[str, Cursor | None]]:
        """Every rewind point held, by neighbour and origin."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM link_rewind ORDER BY neighbour, origin")
            found: dict[str, dict[str, Cursor | None]] = {}
            for row in rows.fetchall():
                point = None
                if row["position"] is not None:
                    point = Cursor(row["neighbour"], row["position"], row["event_id"])
                found.setdefault(row["neighbour"], {})[row["origin"]] = point
            return found

    def take_rewinds(self, origins: set[str]) -> set[str]:
        """Use the rewind points of ``origins``: move each neighbour's cursor back to its
        earliest one (never forward) and drop them, in one transaction.

        Returns the neighbours that had a point, whose links should resume from it.
        """
        if not origins:
            return set()
        marks = ",".join("?" * len(origins))
        with self._lock:
            self._begin()
            try:
                rows = self._conn.execute(
                    f"SELECT * FROM link_rewind WHERE origin IN ({marks})",  # nosec B608
                    tuple(sorted(origins)),
                ).fetchall()
                earliest: dict[str, Cursor | None] = {}
                for row in rows:
                    point = None
                    if row["position"] is not None:
                        point = Cursor(row["neighbour"], row["position"], row["event_id"])
                    peer = row["neighbour"]
                    if peer not in earliest or _before(point, earliest[peer]):
                        earliest[peer] = point
                for peer, point in earliest.items():
                    self._move_back(peer, point)
                self._conn.execute(
                    f"DELETE FROM link_rewind WHERE origin IN ({marks})",  # nosec B608
                    tuple(sorted(origins)),
                )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return set(earliest)

    def _move_back(self, peer: str, point: Cursor | None) -> None:
        row = self._conn.execute(
            "SELECT position FROM cursors WHERE neighbour = ?", (peer,)
        ).fetchone()
        if row is None:
            return  # already from the beginning of the neighbour's log
        if point is None:
            self._conn.execute("DELETE FROM cursors WHERE neighbour = ?", (peer,))
        elif point.position < row["position"]:
            self._write_cursor(point)

    # -- events kept aside for a room this node was added to -----------------------------

    def hold(
        self, event: dict[str, Any], room: str, via: str, cursor: Cursor | None = None
    ) -> None:
        """Keep a replayed event aside (once per id), with the neighbour's cursor if given."""
        with self._lock:
            self._begin()
            try:
                self._conn.execute(
                    "INSERT OR IGNORE INTO scope_held (id, room, via, okey, raw) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (event["id"], room, via, order_key(event), raw_json(event)),
                )
                if cursor is not None:
                    self._write_cursor(cursor)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def held(self, room: str) -> list[tuple[dict[str, Any], str]]:
        """The events kept aside for ``room``, with the neighbour each came from, in display
        order."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT raw, via FROM scope_held WHERE room = ? ORDER BY okey", (room,)
            ).fetchall()
        return [(json.loads(r["raw"]), r["via"]) for r in rows]

    def held_rooms(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT DISTINCT room FROM scope_held ORDER BY room")
            return [r["room"] for r in rows.fetchall()]

    def held_count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) AS n FROM scope_held").fetchone()["n"]

    def drop_held(self, room: str) -> None:
        self._write([("DELETE FROM scope_held WHERE room = ?", (room,))])

    def room_log(self, room: str, upto: int) -> Iterator[StoredEvent]:
        """A room's ``room.create`` and events in log order, up to position ``upto``."""
        after = 0
        while True:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT position, raw FROM log WHERE (id = ? OR room = ?) AND position > ? "
                    "AND position <= ? ORDER BY position LIMIT 500",
                    (room, room, after, upto),
                ).fetchall()
            if not rows:
                return
            for row in rows:
                yield StoredEvent(row["position"], json.loads(row["raw"]))
            after = rows[-1]["position"]

    # -- the scope at a place in a room's display order ------------------------------------

    def scope_at(self, room: str, okey: str) -> Any:
        """The room's scope at a place in its display order: the latest ``room.scope`` held
        before it, else the scope its ``room.create`` set; ``None`` if the room is not held."""
        with self._lock:
            row = self._conn.execute(
                "SELECT raw FROM log WHERE room = ? AND type = 'room.scope' AND okey < ? "
                "ORDER BY okey DESC LIMIT 1",
                (room, okey),
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    "SELECT raw FROM log WHERE id = ? AND type = 'room.create'", (room,)
                ).fetchone()
        return json.loads(row["raw"]).get("data", {}).get("scope") if row else None


def _before(point: Cursor | None, other: Cursor | None) -> bool:
    if other is None:
        return False
    return point is None or point.position < other.position
