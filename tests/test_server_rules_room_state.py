"""The origin refuses to grow an archived room, and any event of a room outside its scope.

Protocol v1, "member.join", "message.post" and "Containment belongs to the room".
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from culture_chat.client import ChatError
from culture_chat.server.rules import Asker, Refusal, check
from culture_chat.store import Store
from tests.server_support import connect, running_node
from tests.store_support import EPOCH_B, event, node_start, room_create

ODIN = {"kind": "agent", "id": "odin-owner"}
ME = {"kind": "agent", "id": "thor-alice"}


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def test_joining_or_posting_in_an_archived_room_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("old")
            alice.join(room)
            alice.send("room.update", {"archived": True}, room=room)
            assert _code(bob.join, room) == "not_permitted"
            assert _code(alice.post, room, "anyone?") == "not_permitted"
            # leaving and un-archiving still work
            alice.send("room.update", {"archived": False}, room=room)
            assert alice.post(room, "back again")
            assert alice.leave(room)


def _remote_room(tmp_path: Path, nodes: list[str]) -> tuple[Store, str]:
    """A store of thor holding a room homed on odin, whose scope is then set to ``nodes``."""
    store = Store(tmp_path / "n.db", "thor")
    store.append(node_start())
    create = room_create(2, scope={"mode": "listed", "nodes": ["odin", "thor"]}, node="odin")
    create["sender"] = ODIN
    store.append(create)
    rid = create["id"]
    store.append(event("member.join", 1, {}, room=rid, sender=ME, epoch=EPOCH_B))
    scope = event(
        "room.scope",
        3,
        {"scope": {"mode": "listed", "nodes": nodes}},
        room=rid,
        node="odin",
        sender=ODIN,
        wall_ms=1764504000100,
    )
    store.append(scope)
    return store, rid


@pytest.mark.parametrize(
    ("etype", "data"),
    [
        ("message.post", {"text": "hi"}),
        ("member.join", {}),
        ("member.leave", {"participant": ME}),
    ],
)
def test_an_event_of_a_room_whose_scope_left_this_node_is_refused(tmp_path, etype, data) -> None:
    store, rid = _remote_room(tmp_path, ["odin"])
    try:
        with pytest.raises(Refusal) as caught:
            check(store, "thor", Asker(ME), etype, rid, data)
        assert caught.value.code == "not_permitted"
        assert "scope" in caught.value.detail
    finally:
        store.close()


def test_an_event_of_a_room_whose_scope_still_holds_this_node_passes(tmp_path) -> None:
    store, rid = _remote_room(tmp_path, ["odin", "thor"])
    try:
        check(store, "thor", Asker(ME), "message.post", rid, {"text": "hi"})
    finally:
        store.close()


# -- a failure to store answers the client and keeps the session ---------------


def test_a_store_failure_on_send_is_answered_and_the_session_goes_on() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("fragile")
            alice.join(room)
            db = sqlite3.connect(node.state / "node.db")
            try:
                db.execute(
                    "CREATE TRIGGER boom BEFORE INSERT ON log "
                    "WHEN json_extract(NEW.raw, '$.data.text') = 'boom' "
                    "BEGIN SELECT RAISE(ABORT, 'boom'); END"
                )
                db.commit()
            finally:
                db.close()
            with pytest.raises(ChatError) as caught:
                alice.send("message.post", {"text": "boom"}, room=room, request="r-boom")
            assert caught.value.code == "invalid"
            assert caught.value.request == "r-boom"
            assert alice.post(room, "the session is still open")
        assert "could not store" in node.stderr_text()
