"""Current state (rooms, threads, members, presence) derived from stored events.

Each fact is kept with the display-order key of the event that set it, and a
new event replaces the fact only when its key is greater. An event that arrives
late therefore lands in its place in the order, and the result does not depend
on the order of arrival. A type this code does not know is logged, not projected.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .ids import order_key, parse_id


def pkey(participant: dict[str, Any]) -> str:
    """A participant as a stable key: canonical JSON."""
    return json.dumps(participant, sort_keys=True, separators=(",", ":"))


def _field(conn: sqlite3.Connection, room: str, field: str, value: Any, okey: str) -> None:
    conn.execute(
        "INSERT INTO room_fields (room, field, value, okey) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (room, field) DO UPDATE SET value = excluded.value, okey = excluded.okey "
        "WHERE excluded.okey > room_fields.okey",
        (room, field, json.dumps(value, sort_keys=True), okey),
    )


def _member(conn: sqlite3.Connection, room: str, who: dict, state: str, okey: str) -> None:
    conn.execute(
        "INSERT INTO members (room, participant, state, okey) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (room, participant) DO UPDATE SET state = excluded.state, "
        "okey = excluded.okey WHERE excluded.okey > members.okey",
        (room, pkey(who), state, okey),
    )


def apply_event(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    """Fold one stored event into the projection tables (inside the caller's transaction)."""
    etype, data, okey = event["type"], event.get("data", {}), order_key(event)
    room = event.get("room")
    if etype == "room.create":
        rid = event["id"]
        conn.execute(
            "INSERT OR IGNORE INTO rooms (id, name, home, owner, irc_channel, okey) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                rid,
                data["name"],
                parse_id(rid).node,
                pkey(event["sender"]),
                data.get("irc_channel"),
                okey,
            ),
        )
        _field(conn, rid, "scope", data["scope"], okey)
        for name in ("title", "topic"):
            if name in data:
                _field(conn, rid, name, data[name], okey)
        _field(conn, rid, "archived", False, okey)
    elif etype in ("room.update", "room.scope") and room:
        for name in ("title", "topic", "archived", "scope"):
            if name in data:
                _field(conn, room, name, data[name], okey)
    elif etype == "member.join" and room:
        _member(conn, room, event["sender"], "joined", okey)
    elif etype == "member.leave" and room:
        _member(conn, room, data["participant"], "left", okey)
    elif etype == "message.post" and room and data.get("thread"):
        conn.execute(
            "INSERT INTO threads (id, room, replies) VALUES (?, ?, 1) "
            "ON CONFLICT (id) DO UPDATE SET replies = replies + 1",
            (data["thread"], room),
        )
    elif etype == "thread.close" and room:
        conn.execute(
            "INSERT INTO threads (id, room, closed_okey, closed_event, closed_reason) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
            "closed_okey = excluded.closed_okey, closed_event = excluded.closed_event, "
            "closed_reason = excluded.closed_reason "
            "WHERE threads.closed_okey IS NULL OR excluded.closed_okey < threads.closed_okey",
            (data["thread"], room, okey, event["id"], data.get("reason")),
        )
    elif etype == "presence.update":
        conn.execute(
            "INSERT INTO presence (participant, state, status, event_id, okey) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (participant) DO UPDATE SET "
            "state = excluded.state, status = excluded.status, event_id = excluded.event_id, "
            "okey = excluded.okey WHERE excluded.okey > presence.okey",
            (pkey(data["participant"]), data["state"], data.get("status"), event["id"], okey),
        )
