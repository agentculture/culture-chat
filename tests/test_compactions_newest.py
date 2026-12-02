"""The last compaction per room lists the rooms with the newest compaction first, before the
limit, and says when rooms were left out (review finding: ``GROUP BY room LIMIT 200`` picked an
arbitrary 200 rooms before the sort)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from culture_chat.observe import compactions, report
from culture_chat.store.schema import DDL

ROOMS = compactions.LIMIT + 5
WALL = 1_700_000_000_000


def _store(path: Path) -> None:
    """``ROOMS`` rooms, one compaction each; a room whose id sorts first compacted longest ago,
    so the rooms an unordered ``GROUP BY room LIMIT`` returns are the oldest."""
    conn = sqlite3.connect(path)
    conn.executescript(DDL)
    for n in range(ROOMS):
        room, wall = f"thor.1.{n:04d}", WALL + n * 1000
        okey = f"{wall:016d}.{0:010d}.thor.1.{n + 10_000:016d}"
        raw = {"type": compactions.COMPACTION, "room": room, "hlc": {"wall_ms": wall}, "data": {}}
        conn.execute(
            "INSERT INTO log (id, digest, type, room, okey, raw) VALUES (?, ?, ?, ?, ?, ?)",
            (f"thor.1.{n + 10_000}", "d", compactions.COMPACTION, room, okey, json.dumps(raw)),
        )
        conn.execute(
            "INSERT INTO rooms (id, name, home, owner, okey) VALUES (?, ?, 'thor', 'x', ?)",
            (room, f"room-{n}", okey),
        )
    conn.commit()
    conn.close()


def test_the_newest_rooms_are_listed_and_the_rest_counted(tmp_path: Path) -> None:
    _store(tmp_path / "node.db")
    now = (WALL + ROOMS * 1000) / 1000
    found = compactions.last_per_room(tmp_path / "node.db", now)
    names = [room["name"] for room in found["rooms"]]
    assert len(names) == compactions.LIMIT
    assert names[0] == f"room-{ROOMS - 1}"  # the newest first
    assert names[-1] == "room-5"  # the five oldest left out
    assert found["left_out"] == 5
    ages = [room["last_s_ago"] for room in found["rooms"]]
    assert ages == sorted(ages)


def test_the_text_says_rooms_were_left_out(tmp_path: Path) -> None:
    _store(tmp_path / "node.db")
    lines = report.lines(report.collect(tmp_path))
    assert (
        lines[-1]
        == "compactions: 5 more room(s) not listed (only the 200 with the newest compaction are)"
    )


def test_nothing_is_said_left_out_within_the_limit(tmp_path: Path) -> None:
    found = compactions.last_per_room(tmp_path / "missing.db")
    assert found == {"rooms": [], "left_out": 0, "error": None}
