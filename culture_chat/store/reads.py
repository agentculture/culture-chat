"""Read side of the node store: the log by position, a room in display order, current state."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from typing import Any, NamedTuple, Protocol

from .membership import Membership
from .projection import pkey

_PAGE = 500


class Record(Protocol):
    """A result row read by column name; what is used of :class:`sqlite3.Row`.

    The store always reads columns by name. Naming only that use keeps a row from
    being taken for a sequence that is indexed by position.
    """

    def keys(self) -> list[str]: ...

    def __getitem__(self, key: str, /) -> Any: ...


class StoredEvent(NamedTuple):
    position: int
    event: dict[str, Any]


class Cursor(NamedTuple):
    """The last position of a neighbour's log processed, and the id of the event there."""

    neighbour: str
    position: int
    event_id: str


class StoreReads:
    """Read methods of :class:`~culture_chat.store.store.Store`; no write happens here."""

    _lock: threading.RLock
    _conn: sqlite3.Connection
    _members: Membership | None = None

    def _all(self, sql: str, args: tuple = ()) -> list[Record]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()) -> Record | None:
        with self._lock:
            return self._conn.execute(sql, args).fetchone()

    # -- reading the log ------------------------------------------------------

    @staticmethod
    def _stored(row: Record) -> StoredEvent:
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

    def _room(self, row: Record) -> dict[str, Any]:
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

    def rooms_of(self, participant: dict[str, Any]) -> set[str]:
        """The ids of the rooms a participant is a member of now (read from memory)."""
        with self._lock:
            return set(self._membership().rooms_of(pkey(participant)))

    def is_member(self, room_id: str, participant: dict[str, Any]) -> bool:
        """Whether a participant is a member of a room now (read from memory)."""
        with self._lock:
            return self._membership().has(room_id, pkey(participant))

    def _membership(self) -> Membership:
        """Who is a member of which room: loaded from the projection once, then kept current.

        The store reloads a room's entry after each stored ``member.join`` or
        ``member.leave`` (and drops the whole map when it rebuilds the projections), so a
        read here equals a read of the ``members`` table without a query per event.
        """
        if self._members is None:
            rows = self._conn.execute(
                "SELECT room, participant FROM members WHERE state = 'joined'"
            ).fetchall()
            self._members = Membership((r["room"], r["participant"]) for r in rows)
        return self._members

    def _reload_room_members(self, room_id: str) -> None:
        """Read one room's members again after a join or leave was committed."""
        if self._members is None:
            return
        rows = self._conn.execute(
            "SELECT participant FROM members WHERE room = ? AND state = 'joined'", (room_id,)
        ).fetchall()
        self._members.set_room(room_id, {r["participant"] for r in rows})

    def thread(self, thread_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM threads WHERE id = ?", (thread_id,))
        return dict(row) if row else None

    def presence(self, participant: dict[str, Any] | None = None) -> Any:
        """Last known presence: one participant's (or ``None``), or every participant's."""

        def shape(r: Record) -> dict[str, Any]:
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
