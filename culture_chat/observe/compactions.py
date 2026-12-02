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
#: The most rooms listed.
LIMIT = 200
# room-level compactions only (a thread's carries ``data.thread``)
_COUNT = (
    "SELECT room, COUNT(*) FROM log WHERE type = ? AND json_extract(raw, '$.data.thread') IS NULL "
    "GROUP BY room LIMIT ?"
)
_LAST = (
    "SELECT json_extract(raw, '$.hlc.wall_ms') FROM log WHERE type = ? AND room = ? "
    "AND json_extract(raw, '$.data.thread') IS NULL ORDER BY okey DESC LIMIT 1"
)


def last_per_room(store: Path, now: float | None = None) -> dict[str, Any]:
    """``{"rooms": [{room, name, count, last_s_ago}], "error": text or None}``, newest first."""
    if not store.is_file():
        return {"rooms": [], "error": None}
    clock = time.time() if now is None else now
    try:
        conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error as err:
        return {"rooms": [], "error": f"the store cannot be opened: {type(err).__name__}"}
    try:
        rooms = _read(conn, clock)
    except sqlite3.Error as err:
        return {"rooms": [], "error": f"the store cannot be read: {type(err).__name__}"}
    finally:
        conn.close()
    return {"rooms": rooms, "error": None}


def _read(conn: sqlite3.Connection, clock: float) -> list[dict[str, Any]]:
    found = []
    counted = conn.execute(_COUNT, (COMPACTION, LIMIT)).fetchall()
    for room, count in counted:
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
    return sorted(found, key=lambda r: (r["last_s_ago"] is None, r["last_s_ago"] or 0.0))
