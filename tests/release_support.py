"""The released 0.12.3 build, and what a newer build adds to the node's store."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from culture_chat.store.schema import DDL
from tests.service_support import REPO, build_wheel

#: The commit of release 0.12.3 (this repo has no tags). Only its own history is read.
RELEASED_0_12_3 = "25fde2d"


def released_wheel(base: Path) -> Path:
    """Build the released 0.12.3 wheel from its commit, in a temporary directory, offline."""
    probe = subprocess.run(
        ["git", "-C", str(REPO), "cat-file", "-e", f"{RELEASED_0_12_3}^{{commit}}"],
        capture_output=True,
    )
    if probe.returncode != 0:
        pytest.skip(f"commit {RELEASED_0_12_3} (release 0.12.3) is not in this clone")
    source = base / "source-0.12.3"
    source.mkdir()
    archive = subprocess.run(
        ["git", "-C", str(REPO), "archive", RELEASED_0_12_3],
        capture_output=True,
        check=True,
    )
    subprocess.run(["tar", "-x", "-C", str(source)], input=archive.stdout, check=True)
    return build_wheel(base, "0.12.3", source)


def add_what_a_newer_build_adds(db: Path) -> None:
    """Write into ``db`` what the later tasks of this delivery add, and nothing else.

    The tables this build adds, each with a row in it: link rewind points (``link_rewind``)
    and events kept aside for a room this node was added to (``scope_held``), both created by
    this build's own schema (``culture_chat/store/schema.py``) when it opened the store; a
    table still planned (a read of threads with no reply); and one event of a type 0.12.3
    does not know (a compaction), stored in the log as a node would store it. The schema
    version stays 1.
    """
    conn = sqlite3.connect(db)
    try:
        for stmt in DDL.split(";\n"):  # what this build creates; already there after it ran
            if stmt.strip():
                conn.execute(stmt)
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS thread_unanswered (
                thread TEXT PRIMARY KEY, room TEXT NOT NULL, since_okey TEXT NOT NULL
            );
            INSERT INTO link_rewind VALUES ('atlas', 'odin', 1, 'thor.X.1');
            INSERT INTO link_rewind VALUES ('atlas', 'loki', NULL, NULL);
            INSERT INTO scope_held VALUES ('odin.X.1', 'odin.X.1', 'atlas', 'k', '{}');
            """)
        row = conn.execute(
            "SELECT id, room, okey, raw FROM log WHERE type = 'message.post' "
            "ORDER BY position DESC LIMIT 1"
        ).fetchone()
        event_id, room, okey, raw = row
        ev = json.loads(raw)
        ev["id"] = event_id.rsplit(".", 1)[0] + ".9999"
        ev["type"] = "room.compact"
        ev["data"] = {"through": event_id}
        conn.execute(
            "INSERT INTO log (id, digest, type, room, thread, okey, raw) "
            "VALUES (?, 'x', 'room.compact', ?, NULL, ?, ?)",
            (ev["id"], room, okey + "~", json.dumps(ev, sort_keys=True)),
        )
        conn.commit()
    finally:
        conn.close()
