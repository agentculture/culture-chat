"""Durability of the node store: kill -9, restore, duplicates (protocol "Storage")."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from culture_chat.store import Store
from tests.store_support import message, node_start, room_create

REPO = Path(__file__).resolve().parent.parent

CHILD = textwrap.dedent(
    """
    import json, sys
    from culture_chat.store import Store

    store = Store(sys.argv[1], "thor")
    first = store.next_id()
    store.append(
        {
            "v": 1, "id": first, "type": "node.start",
            "hlc": store.next_hlc(1764504000000),
            "sender": {"kind": "node", "node": "thor"},
            "data": {"software": "child"}, "sig": "ed25519:" + "A" * 86 + "==",
        }
    )
    room = store.next_id()
    store.append(
        {
            "v": 1, "id": room, "type": "room.create",
            "hlc": store.next_hlc(1764504000000),
            "sender": {"kind": "agent", "id": "thor-culture-chat"},
            "data": {"name": "general", "scope": {"mode": "mesh"}},
            "sig": "ed25519:" + "A" * 86 + "==",
        }
    )
    print("ROOM " + room, flush=True)
    while True:
        eid = store.next_id()
        ev = {
            "v": 1, "id": eid, "type": "message.post", "room": room,
            "hlc": store.next_hlc(1764504000000),
            "sender": {"kind": "agent", "id": "thor-culture-chat"},
            "data": {"text": "message " + eid}, "sig": "ed25519:" + "A" * 86 + "==",
        }
        result = store.append(ev)
        print("ACK " + eid + " " + str(result.position), flush=True)
    """
)


def test_acknowledged_message_survives_sigkill(tmp_path: Path) -> None:
    path = tmp_path / "node.db"
    env = dict(os.environ, PYTHONPATH=str(REPO))
    proc = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(path)],
        stdout=subprocess.PIPE,
        text=True,
        env=env,
        cwd=tmp_path,
    )
    acked: list[tuple[str, int]] = []
    room = ""
    try:
        for line in proc.stdout:
            parts = line.split()
            if parts[0] == "ROOM":
                room = parts[1]
            else:
                acked.append((parts[1], int(parts[2])))
            if len(acked) >= 25:
                break
        proc.kill()  # SIGKILL: no handler runs, no connection is closed
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == -9
    assert len(acked) == 25

    with Store(path, "thor") as store:
        for event_id, position in acked:
            got = store.get(event_id)
            assert got is not None, f"acknowledged {event_id} was lost"
            assert got.position == position
            assert got.event["id"] == event_id
            assert got.event["data"]["text"] == "message " + event_id
        events = list(store.iter_log())
        assert [e.position for e in events] == list(range(1, len(events) + 1))
        assert len({e.event["id"] for e in events}) == len(events)
        shown = store.room_events(room)
        assert {e["id"] for e in shown} >= {i for i, _ in acked}
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    conn.close()


def test_store_is_wal_with_synchronous_full(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        assert store.pragma("journal_mode") == "wal"
        assert store.pragma("synchronous") == 2  # FULL
    assert (tmp_path / "n.db").stat().st_mode & 0o077 == 0


def test_restored_store_never_reuses_an_id(tmp_path: Path) -> None:
    path = tmp_path / "node.db"
    issued: list[str] = []

    store = Store(path, "thor")
    issued.append(store.next_id())
    store.append(node_start(1, epoch=store.epoch))
    room = store.next_id()
    issued.append(room)
    store.append(room_create(2, epoch=store.epoch))
    first_epoch = store.epoch
    snapshot = tmp_path / "copy.db"
    store.backup(snapshot)

    for _ in range(5):  # written after the copy, lost by the restore
        eid = store.next_id()
        issued.append(eid)
        store.append(message(int(eid.rsplit(".", 1)[1]), room, epoch=store.epoch))
    lost = store.get(issued[-1]).event
    store.close()

    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    shutil.copy(snapshot, path)  # the restore

    with Store(path, "thor") as restored:
        assert restored.epoch != first_epoch
        assert restored.get(issued[-1]) is None  # really restored
        after = [restored.next_id() for _ in range(20)]
        assert not set(after) & set(issued)
        assert after[0].endswith(".1")
        # A neighbour replays the lost event: it is stored again, once.
        assert restored.append(lost).status == "stored"
        assert restored.append(lost).status == "duplicate"


def test_every_open_draws_a_new_epoch(tmp_path: Path) -> None:
    epochs = []
    for _ in range(5):
        with Store(tmp_path / "n.db", "thor") as store:
            epochs.append(store.epoch)
            assert store.next_id() == f"thor.{store.epoch}.1"
            assert store.next_id() == f"thor.{store.epoch}.2"
    assert len(set(epochs)) == 5
    assert epochs == sorted(epochs)


def test_store_refuses_another_node(tmp_path: Path) -> None:
    Store(tmp_path / "n.db", "thor").close()
    with pytest.raises(ValueError):
        Store(tmp_path / "n.db", "atlas")
    with pytest.raises(ValueError):
        Store(tmp_path / "m.db", "Bad-Node")

