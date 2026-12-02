"""A room whose ``room.create`` the store fails to keep leaves no creator's grant behind.

``Node.originate`` calls ``before`` (the registry's ``expect``) before it stores the event; if
the store then raises, the undo ``expect`` returned is called, so no grant is held in the copy,
or retried into Postgres, for a room id that was never stored.
"""

from __future__ import annotations

import sqlite3

import pytest

from culture_chat.server.keys import NodeKey
from culture_chat.server.node import Node
from culture_chat.server.registry import Registry, Snapshot
from culture_chat.store import Store

ANN = "ann@example.com"
NODE = "thor"
SCOPE = {"mode": "listed", "nodes": [NODE]}
PERSON = {"kind": "person", "email": ANN}


def test_a_failed_store_takes_the_added_grant_back(tmp_path, monkeypatch) -> None:
    store = Store(tmp_path / "n.db", NODE)
    try:
        node = Node(NODE, store, NodeKey.load_or_create(tmp_path / "node.key"))
        node.start()
        registry = Registry(lambda: [])
        registry.copy = Snapshot.of([(ANN, "approved", None, None)])
        seen: list[str] = []

        def before(room: str):
            seen.append(room)
            return registry.expect(ANN, room)

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(store, "append", broken)
        with pytest.raises(sqlite3.OperationalError):
            node.originate("room.create", PERSON, {"name": "lost", "scope": SCOPE}, before=before)
        assert len(seen) == 1
        assert not registry._added
        assert not registry.may_see(ANN, seen[0])
        assert store.room(seen[0]) is None
        monkeypatch.undo()
        kept = node.originate(
            "room.create", PERSON, {"name": "kept", "scope": SCOPE}, before=before
        )
        assert registry.may_send(ANN, kept.event["id"])  # a stored room keeps its grant
    finally:
        store.close()
