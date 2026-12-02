"""The released 0.12.3 build, and what a newer build adds to the node's store."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from culture_chat.server.keys import NodeKey
from culture_chat.server.node import Node
from culture_chat.store import Cursor, Store
from tests.service_support import REPO, build_wheel

#: The commit of release 0.12.3 (this repo has no tags). Only its own history is read.
RELEASED_0_12_3 = "25fde2d"
RUN_ID = "thor-bridge.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"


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
    """Write into ``db`` what this build adds, through this build's own store, and nothing else.

    The node is stopped. Opening the store creates this build's tables and indexes
    (``culture_chat/store/schema.py``). Then, signed by the node's key as the node would sign
    them: a bridge's ``run.notice`` and a compactor's ``room.compaction`` in the room of the
    latest message (each sender joined first), both per their contract
    (``contract/run.notice.json``, ``contract/room.compaction.json``) and types 0.12.3 does not
    know; a rewind point per kind (``link_rewind``); and one event kept aside for a replay
    (``scope_held``, ``scope_held_since``). The schema version stays 1.
    """
    store = Store(db, "thor")
    try:
        node = Node("thor", store, NodeKey.load_or_create(db.parent / "node.key"))
        post = [s.event for s in store.iter_log(0) if s.event["type"] == "message.post"][-1]
        room, root = post["room"], post["id"]
        bridge = {"kind": "agent", "id": "thor-bridge"}
        compactor = {"kind": "agent", "id": "thor-compact"}
        notice = {"text": "not passed on", "thread": root, "reply_to": root, "run_id": RUN_ID}
        gist = {"first": root, "last": root, "model": "gateway-chat", "text": "the gist"}
        node.originate("member.join", bridge, {}, room=room)
        sent = node.originate("run.notice", bridge, notice, room=room).event
        node.originate("member.join", compactor, {}, room=room)
        node.originate("room.compaction", compactor, gist, room=room)
        store.note_rewind("atlas", "odin", Cursor("atlas", 1, f"atlas.{store.epoch}.1"))
        store.note_rewind("atlas", "loki", None)
        kept = dict(sent, id=f"odin.{store.epoch}.9")  # an event of another origin, kept aside
        store.hold(kept, room, "atlas")
    finally:
        store.close()
