"""The last compaction of each room, read from the node's store (read only; no content).

Only a room's id, its name, how many room-level compactions it has and the wall time of the
last one leave this module: never a compaction's text. The store is opened read only with a
one-second wait for a lock, so a busy node never holds this up; a store that cannot be read is
reported as such.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

COMPACTION = "room.compaction"
#: The most rooms listed: those whose last compaction is newest.
LIMIT = 200
# room-level compactions only (a thread's carries ``data.thread``). ``okey`` sorts by the event's
# wall time first (``store.ids.order_key``), so its greatest per room is the room's newest
# compaction, and the rooms are ordered by it before the limit (one row more says rooms were
# left out).
_COUNT = (
    "SELECT room, COUNT(*), MAX(okey) AS newest FROM log WHERE type = ? "
    "AND json_extract(raw, '$.data.thread') IS NULL GROUP BY room ORDER BY newest DESC LIMIT ?"
)
_LAST = (
    "SELECT json_extract(raw, '$.hlc.wall_ms') FROM log WHERE type = ? AND room = ? "
    "AND json_extract(raw, '$.data.thread') IS NULL ORDER BY okey DESC LIMIT 1"
)
_ROOMS = (
    "SELECT COUNT(DISTINCT room) FROM log WHERE type = ? "
    "AND json_extract(raw, '$.data.thread') IS NULL"
)


def last_per_room(store: Path, now: float | None = None) -> dict[str, Any]:
    """``{"rooms": [{room, name, count, last_s_ago}], "left_out": n, "error": text or None}``,
    newest first: at most :data:`LIMIT` rooms, ``left_out`` the number of rooms not listed."""
    if not store.is_file():
        return {"rooms": [], "left_out": 0, "error": None}
    clock = time.time() if now is None else now
    try:
        conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error as err:
        return {"rooms": [], "left_out": 0, "error": f"the store cannot be opened: {_kind(err)}"}
    try:
        rooms, left_out = _read(conn, clock)
    except sqlite3.Error as err:
        return {"rooms": [], "left_out": 0, "error": f"the store cannot be read: {_kind(err)}"}
    finally:
        conn.close()
    return {"rooms": rooms, "left_out": left_out, "error": None}


def _kind(err: BaseException) -> str:
    return type(err).__name__


def _read(conn: sqlite3.Connection, clock: float) -> tuple[list[dict[str, Any]], int]:
    found = []
    counted = conn.execute(_COUNT, (COMPACTION, LIMIT + 1)).fetchall()
    left_out = 0
    if len(counted) > LIMIT:
        counted = counted[:LIMIT]
        left_out = conn.execute(_ROOMS, (COMPACTION,)).fetchone()[0] - LIMIT
    for room, count, _newest in counted:
        last = conn.execute(_LAST, (COMPACTION, room)).fetchone()
        named = conn.execute("SELECT name FROM rooms WHERE id = ?", (room,)).fetchone()
        wall = last[0] if last and isinstance(last[0], (int, float)) else None
        found.append(
            {
                "room": room,
                "name": named[0] if named else None,
                "count": count,
                "last_s_ago": None if wall is None else round(max(0.0, clock - wall / 1000), 1),
            }
        )
    return found, left_out
