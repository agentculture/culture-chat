"""Events kept aside for a room this node was added to (design record Decision 7).

Table ``scope_held``: events of a room replayed to this node before a ``room.scope`` admitted
it. They are not in the log and never delivered; the federation judges them once the room's
home node admits this node (``federation/replay.py``). Table ``scope_held_since`` says when each
was kept, so one never admitted is dropped after a stated age (:meth:`KeptEvents.expire_held`).

Every read on the path of one replayed event is one indexed lookup, and the counts (all kept,
and kept per neighbour) are held in memory, so keeping an event costs the same however many
are kept. Admission reads a room's kept events a page at a time (:meth:`KeptEvents.held_page`).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from .ids import order_key, raw_json
from .reads import Cursor

#: Rows read or removed in one statement.
_PAGE = 500


class KeptEvents:
    """Methods of :class:`~culture_chat.store.store.Store` for the events kept aside."""

    _lock: threading.RLock
    _conn: sqlite3.Connection
    _now: Any
    _kept: Counter[str] | None = None  # kept events per neighbour, loaded once
    _timed = False  # every kept event has a time (checked once per open store)

    def _begin(self) -> None:  # pragma: no cover - the store's own
        raise NotImplementedError

    def _write_cursor(self, cursor: Cursor) -> None:  # pragma: no cover - the store's own
        raise NotImplementedError

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction under the store's lock: committed, or rolled back on error."""
        with self._lock:
            self._begin()
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def _counts(self) -> Counter[str]:
        if self._kept is None:
            rows = self._conn.execute("SELECT via, COUNT(*) AS n FROM scope_held GROUP BY via")
            self._kept = Counter({r["via"]: r["n"] for r in rows.fetchall()})
        return self._kept

    def hold(
        self, event: dict[str, Any], room: str, via: str, cursor: Cursor | None = None
    ) -> None:
        """Keep a replayed event aside (once per id), with the neighbour's cursor if given."""
        with self._lock:
            counts = self._counts()
            with self._transaction() as conn:
                added = conn.execute(
                    "INSERT OR IGNORE INTO scope_held (id, room, via, okey, raw) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (event["id"], room, via, order_key(event), raw_json(event)),
                ).rowcount
                if added:
                    conn.execute(
                        "INSERT OR REPLACE INTO scope_held_since (id, kept_ms) VALUES (?, ?)",
                        (event["id"], self._now()),
                    )
                if cursor is not None:
                    self._write_cursor(cursor)
            if added:
                counts[via] += 1

    def held(self, room: str) -> list[tuple[dict[str, Any], str]]:
        """Every event kept aside for ``room``, with the neighbour each came from, in display
        order (all at once: for diagnosis and tests; admission reads :meth:`held_page`)."""
        found: list[tuple[dict[str, Any], str]] = []
        after = ""
        while page := self.held_page(room, after):
            found += [(ev, via) for _, ev, via in page]
            after = page[-1][0]
        return found

    def held_page(self, room: str, after: str = "") -> list[tuple[str, dict[str, Any], str]]:
        """Up to one page of ``room``'s kept events after the display-order key ``after``:
        ``(key, event, neighbour)``, in display order."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT okey, raw, via FROM scope_held WHERE room = ? AND okey > ? "
                "ORDER BY okey LIMIT ?",
                (room, after, _PAGE),
            ).fetchall()
        return [(r["okey"], json.loads(r["raw"]), r["via"]) for r in rows]

    def held_event(self, event_id: str) -> tuple[dict[str, Any], str] | None:
        """One kept event by id, with the neighbour it came from."""
        with self._lock:
            row = self._conn.execute(
                "SELECT raw, via FROM scope_held WHERE id = ?", (event_id,)
            ).fetchone()
        return (json.loads(row["raw"]), row["via"]) if row else None

    def holds_create(self, room: str) -> bool:
        """Whether the ``room.create`` of ``room`` is kept (a room's id is its creation's)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM scope_held WHERE id = ? AND room = ?", (room, room)
            ).fetchone()
        return row is not None

    def holds_any(self, room: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM scope_held WHERE room = ? LIMIT 1", (room,)
            ).fetchone()
        return row is not None

    def held_scopes(self, room: str) -> list[tuple[dict[str, Any], str]]:
        """The ``room.scope`` events kept for ``room``, in display order (``scope_held_scopes``)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT raw, via FROM scope_held WHERE room = ? "
                "AND json_extract(raw, '$.type') = 'room.scope' ORDER BY okey",
                (room,),
            ).fetchall()
        return [(json.loads(r["raw"]), r["via"]) for r in rows]

    def held_rooms(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT DISTINCT room FROM scope_held ORDER BY room")
            return [r["room"] for r in rows.fetchall()]

    def held_count(self, via: str | None = None) -> int:
        """Events kept, in all or from the neighbour ``via`` (read from memory)."""
        with self._lock:
            counts = self._counts()
            return counts[via] if via is not None else sum(counts.values())

    def drop_held(self, room: str) -> None:
        """Remove every event kept for ``room``."""
        with self._lock:
            ids = [
                r["id"]
                for r in self._conn.execute("SELECT id FROM scope_held WHERE room = ?", (room,))
            ]
        self.drop_held_ids(ids)

    def drop_held_ids(self, ids: Iterable[str]) -> int:
        """Remove kept events by id, a page per transaction; returns how many were removed."""
        ids = list(ids)
        removed = 0
        for start in range(0, len(ids), _PAGE):
            removed += self._drop_page(ids[start : start + _PAGE])
        return removed

    def _drop_page(self, ids: list[str]) -> int:
        marks = ",".join("?" * len(ids))
        with self._lock:
            counts = self._counts()
            with self._transaction() as conn:  # marks: only "?" placeholders, values bound
                rows = conn.execute(
                    f"SELECT via FROM scope_held WHERE id IN ({marks})", ids  # nosec B608
                ).fetchall()
                conn.execute(f"DELETE FROM scope_held WHERE id IN ({marks})", ids)  # nosec B608
                conn.execute(
                    f"DELETE FROM scope_held_since WHERE id IN ({marks})", ids  # nosec B608
                )
            for row in rows:
                counts[row["via"]] -= 1
                if counts[row["via"]] <= 0:
                    del counts[row["via"]]
        return len(rows)

    def expire_held(self, age_ms: int) -> int:
        """Drop every event kept more than ``age_ms`` ago; returns how many.

        A kept event with no time (kept by a build without ``scope_held_since``) is given the
        time of this call, so it is judged by age from now.
        """
        if not self._timed:
            self._give_times()
        before_ms = self._now() - age_ms
        removed = 0
        while True:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id FROM scope_held_since WHERE kept_ms < ? LIMIT ?",
                    (before_ms, _PAGE),
                ).fetchall()
            if not rows:
                return removed
            removed += self._drop_page([r["id"] for r in rows])

    def _give_times(self) -> None:
        with self._transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO scope_held_since (id, kept_ms) "
                "SELECT id, ? FROM scope_held "
                "WHERE id NOT IN (SELECT id FROM scope_held_since)",
                (self._now(),),
            )
            conn.execute("DELETE FROM scope_held_since WHERE id NOT IN (SELECT id FROM scope_held)")
        self._timed = True
