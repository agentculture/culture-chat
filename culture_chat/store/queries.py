"""Paged reads for the query frames (client protocol 2): rooms, members, threads, presence.

Each read returns at most ``limit`` rows after a key, in the order of that key, so a page costs
one indexed range read however large the table is. Nothing here decides who may see a row: the
server filters with the same access functions delivery uses (``culture_chat/server/queries.py``).
No write happens here, and the schema gains only indexes (``log_roots`` and ``rooms_by_okey``,
``schema.py``).
"""

from __future__ import annotations

import json
from typing import Any

from .reads import StoreReads


class StoreQueries(StoreReads):
    """The paged read methods of :class:`~culture_chat.store.store.Store`."""

    def room_keys(self, after: str | None, limit: int) -> list[tuple[str, str]]:
        """``(room id, display-order key)`` of up to ``limit`` rooms after the key ``after``:
        one range read of the index ``rooms_by_okey``."""
        rows = self._all(
            "SELECT id, okey FROM rooms WHERE okey > ? ORDER BY okey LIMIT ?",
            (after or "", limit),
        )
        return [(r["id"], r["okey"]) for r in rows]

    def member_rows(self, room: str, after: str | None, limit: int) -> list[dict[str, Any]]:
        """A room's members and their state, by participant key, after the key ``after``."""
        rows = self._all(
            "SELECT participant, state FROM members WHERE room = ? AND participant > ? "
            "ORDER BY participant LIMIT ?",
            (room, after or "", limit),
        )
        return [
            {
                "key": r["participant"],
                "participant": json.loads(r["participant"]),
                "state": r["state"],
            }
            for r in rows
        ]

    def thread_roots(
        self, room: str, after: str | None, limit: int, *, started: bool = False
    ) -> list[dict[str, Any]]:
        """A room's thread roots in display order after the key ``after``.

        A root is a message posted with no ``thread`` of its own; it is a thread whether or not
        a reply names it (the ``threads`` table holds a row only once it has a reply or a close).
        Read from the log through the partial index ``log_roots``; the latest reply is two
        seeks into ``log_thread_order``. ``started`` keeps only roots with a reply or a close, read
        from the ``threads`` table (``threads_by_room``) so it costs what those threads cost.
        """
        select = (
            "SELECT l.id, l.okey, json_extract(l.raw, '$.sender') AS sender, "
            "COALESCE(t.replies, 0) AS replies, t.closed_event, t.closed_okey, t.closed_reason, "
            "(SELECT r.okey FROM log r WHERE r.thread = l.id ORDER BY r.okey DESC LIMIT 1) "
            "AS last_okey, "
            "(SELECT r.id FROM log r WHERE r.thread = l.id ORDER BY r.okey DESC LIMIT 1) "
            "AS last_id "
        )
        if started:  # driven by the threads that have a reply or a close, not by every root
            sql = (
                select
                + "FROM threads t INDEXED BY threads_by_room CROSS JOIN log l ON l.id = t.id "
                "WHERE t.room = ? AND l.room = ? AND l.type = 'message.post' "
                "AND l.thread IS NULL AND l.okey > ? "
                "AND (t.replies > 0 OR t.closed_event IS NOT NULL) ORDER BY l.okey LIMIT ?"
            )
            args = (room, room, after or "", limit)
        else:
            sql = (
                select + "FROM log l LEFT JOIN threads t ON t.id = l.id "
                "WHERE l.room = ? AND l.type = 'message.post' AND l.thread IS NULL "
                "AND l.okey > ? ORDER BY l.okey LIMIT ?"
            )
            args = (room, after or "", limit)
        rows = self._all(sql, args)
        return [_thread(r) for r in rows]

    def presence_rows(self, after: str | None, limit: int) -> list[dict[str, Any]]:
        """Last known presence by participant key, after the key ``after``."""
        rows = self._all(
            "SELECT participant, state, status, event_id FROM presence WHERE participant > ? "
            "ORDER BY participant LIMIT ?",
            (after or "", limit),
        )
        return [
            {
                "key": r["participant"],
                "state": r["state"],
                "status": r["status"],
                "event": r["event_id"],
            }
            for r in rows
        ]

    def rooms_of_key(self, key: str) -> frozenset[str]:
        """The rooms the participant with this key is a member of now (read from memory)."""
        with self._lock:
            return self._membership().rooms_of(key)


def _thread(row: Any) -> dict[str, Any]:
    latest = max(k for k in (row["okey"], row["last_okey"], row["closed_okey"]) if k)
    found: dict[str, Any] = {
        "key": row["okey"],
        "root": row["id"],
        "sender": json.loads(row["sender"]),
        "replies": row["replies"],
        "last_ms": int(latest[:16]),  # order_key: 16 zero-padded digits of hlc.wall_ms first
        "closed": row["closed_event"] is not None,
    }
    if row["last_id"]:
        found["last_reply"] = row["last_id"]
    if row["closed_reason"]:
        found["reason"] = row["closed_reason"]
    return found
