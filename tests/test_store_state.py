"""Rooms, threads, messages, presence, order, duplicates and the clock after a restart."""

from __future__ import annotations

from pathlib import Path

import pytest

from culture_chat.store import Cursor, Store
from tests.store_support import (
    AGENT,
    EPOCH_A,
    EPOCH_B,
    OTHER,
    event,
    message,
    node_start,
    room_create,
)

ROOM = f"thor.{EPOCH_A}.2"


def seed(store: Store) -> None:
    store.append(node_start(1))
    store.append(room_create(2))
    store.append(event("member.join", 3, {}, room=ROOM))
    store.append(message(4, ROOM, "root message"))
    store.append(message(5, ROOM, "a reply", thread=f"thor.{EPOCH_A}.4", wall_ms=1764504000001))
    store.append(
        event(
            "room.update",
            6,
            {"title": "General", "topic": "chat", "archived": False},
            room=ROOM,
            wall_ms=1764504000002,
        )
    )
    store.append(
        event(
            "presence.update",
            7,
            {"participant": AGENT, "state": "online", "status": "busy"},
            wall_ms=1764504000003,
        )
    )
    store.append(
        event("thread.close", 8, {"thread": f"thor.{EPOCH_A}.4"}, room=ROOM, wall_ms=1764504000004)
    )


def test_state_is_read_back_after_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "n.db"
    with Store(path, "thor") as store:
        seed(store)
    with Store(path, "thor") as store:
        (room,) = store.rooms()
        assert room["id"] == ROOM
        assert room["name"] == "general"
        assert room["home"] == "thor"
        assert room["owner"] == AGENT
        assert room["title"] == "General"
        assert room["topic"] == "chat"
        assert room["archived"] is False
        assert room["scope"]["mode"] == "listed"
        assert store.room_by_name("general")["id"] == ROOM
        assert store.members(ROOM) == [{"participant": AGENT, "state": "joined"}]
        texts = [e["data"]["text"] for e in store.room_events(ROOM, types=["message.post"])]
        assert texts == ["root message", "a reply"]
        thread = store.thread(f"thor.{EPOCH_A}.4")
        assert thread["room"] == ROOM
        assert thread["replies"] == 1
        assert thread["closed_event"] == f"thor.{EPOCH_A}.8"
        replies = store.room_events(ROOM, thread=f"thor.{EPOCH_A}.4")
        assert [e["data"]["text"] for e in replies] == ["a reply"]
        (presence,) = store.presence()
        assert presence["participant"] == AGENT
        assert presence["state"] == "online"
        assert presence["status"] == "busy"
        assert store.presence(OTHER) is None


def test_projection_rebuilds_to_the_same_state(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        seed(store)
        before = (store.rooms(), store.presence(), store.thread(f"thor.{EPOCH_A}.4"))
        store.rebuild_projections()
        after = (store.rooms(), store.presence(), store.thread(f"thor.{EPOCH_A}.4"))
        assert after == before


def test_latest_in_display_order_wins_even_when_it_arrives_first(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        store.append(room_create(2))
        newer = event("presence.update", 3, {"participant": AGENT, "state": "away"}, wall_ms=900)
        older = event("presence.update", 9, {"participant": AGENT, "state": "online"}, wall_ms=800)
        store.append(newer)
        store.append(older)  # late: stored, but does not replace
        assert store.presence(AGENT)["state"] == "away"
        assert store.get(older["id"]) is not None
        u1 = event("room.update", 4, {"topic": "new"}, room=ROOM, wall_ms=900)
        u2 = event("room.update", 5, {"topic": "old"}, room=ROOM, wall_ms=800)
        store.append(u1)
        store.append(u2)
        assert store.rooms()[0]["topic"] == "new"


def test_display_order_key_and_late_arrival(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        store.append(room_create(2))
        ids = {}
        specs = [  # (label, node, epoch, seq, wall, logical)
            ("c", "thor", EPOCH_A, 10, 100, 1),
            ("a", "thor", EPOCH_A, 9, 100, 0),
            ("d", "atlas", EPOCH_A, 1, 100, 1),  # same hlc as c: node decides
            ("e", "thor", EPOCH_B, 1, 100, 1),  # same node as c: epoch decides
            ("f", "thor", EPOCH_A, 11, 100, 1),  # same epoch as c: seq as a NUMBER
            ("b", "thor", EPOCH_A, 100, 50, 7),  # arrives last, shown first
        ]
        for label, node, epoch, seq, wall, logical in specs:
            ev = message(seq, ROOM, label, node=node, epoch=epoch, wall_ms=wall, logical=logical)
            ids[label] = ev["id"]
            store.append(ev)
        shown = [e["data"]["text"] for e in store.room_events(ROOM, types=["message.post"])]
        # wall, logical, node (atlas < thor), epoch (A < B), seq numerically (10 < 11)
        assert shown == ["b", "a", "d", "c", "f", "e"]
        after_d = store.room_events(ROOM, types=["message.post"], after=ids["d"])
        assert [e["data"]["text"] for e in after_d] == ["c", "f", "e"]
        assert [
            e["data"]["text"] for e in store.room_events(ROOM, types=["message.post"], limit=2)
        ] == [
            "b",
            "a",
        ]


def test_log_is_read_by_position_and_cursor(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        seed(store)
        assert store.last_position() == 8
        assert [s.position for s in store.iter_log(after=3, upto=6)] == [4, 5, 6]
        assert [s.position for s in store.iter_log(after=8)] == []
        assert store.id_at(4) == f"thor.{EPOCH_A}.4"
        assert store.id_at(99) is None
        assert store.cursor("atlas") is None
        ev = message(4, ROOM, "from atlas", node="atlas")
        r = store.append(ev, cursor=Cursor("atlas", 17, ev["id"]))
        assert r.status == "stored"
        assert r.position == 9
        assert store.cursor("atlas") == Cursor("atlas", 17, ev["id"])
        dup = store.append(ev, cursor=Cursor("atlas", 18, ev["id"]))
        assert dup.status == "duplicate"
        assert dup.position == 9
        assert store.cursor("atlas").position == 18  # a duplicate is processed
        store.set_cursor(Cursor("atlas", 19, "atlas.X.1"))  # a refused event
        assert store.cursor("atlas").position == 19
    with Store(tmp_path / "n.db", "thor") as store:
        assert store.cursor("atlas").position == 19


def test_duplicate_same_content_and_conflict(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        store.append(room_create(2))
        first = message(3, ROOM, "one")
        assert store.append(first).status == "stored"
        assert store.recognise(first) == "same"
        again = store.append(first)
        assert again.status == "duplicate"
        assert again.position == 2
        other = message(3, ROOM, "two")
        assert store.recognise(other) == "conflict"
        refused = store.append(other)
        assert refused.status == "conflict"
        assert refused.position == 2
        assert store.get(first["id"]).event["data"]["text"] == "one"  # first is kept
        assert store.last_position() == 2
        assert len(store.audit()) == 1
        assert store.audit()[0]["id"] == first["id"]
        assert store.recognise(message(4, ROOM)) == "new"


def test_hlc_is_read_back_at_start_and_skew_is_not_adopted(tmp_path: Path) -> None:
    path = tmp_path / "n.db"
    with Store(path, "thor") as store:
        assert store.hlc == {"wall_ms": 0, "logical": 0}
        a = store.next_hlc(1000)
        b = store.next_hlc(1000)
        c = store.next_hlc(999)
        assert a == {"wall_ms": 1000, "logical": 0}
        assert b == {"wall_ms": 1000, "logical": 1}
        assert c == {"wall_ms": 1000, "logical": 2}
        for n, h in enumerate((a, b, c), start=1):
            store.append(node_start(n, wall_ms=h["wall_ms"], logical=h["logical"]))
        # a received event 59 s ahead is adopted; 61 s ahead is stored but not adopted
        ok = message(1, ROOM, node="atlas", wall_ms=1000 + 59_000, logical=3)
        r = store.append(ok, now_ms=1000)
        assert not r.skewed
        assert store.hlc == {"wall_ms": 60_000, "logical": 3}
        far = message(2, ROOM, node="atlas", wall_ms=1000 + 61_000, logical=0)
        r = store.append(far, now_ms=1000)
        assert r.status == "stored"
        assert r.skewed
        assert store.hlc == {"wall_ms": 60_000, "logical": 3}
    with Store(path, "thor") as store:
        assert store.hlc == {"wall_ms": 60_000, "logical": 3}
        assert store.next_hlc(2000) == {"wall_ms": 60_000, "logical": 4}


def test_malformed_events_are_refused(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        for bad in ({}, {"id": "nope"}, {"id": f"thor.{EPOCH_A}.1", "type": "x"}):
            with pytest.raises(ValueError):
                store.append(bad)
        assert store.last_position() == 0


def test_unknown_future_type_is_stored_not_projected(tmp_path: Path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        future = event("reaction.add", 5, {"x": 1}, room=ROOM, check=False)
        assert store.append(future).status == "stored"
        assert store.get(future["id"]).event["type"] == "reaction.add"
