"""How a node judges a room replayed to it after a ``room.scope`` added it (Decision 7).

In process, on one store: what is kept aside (never stored in the log, never delivered), what
admits it (a ``room.scope`` signed by the room's home node, from the room's owner, whose scope
includes this node), and that the kept events are then judged in display order, each origin
by the scope at the event's place. The real-process tests are
``tests/test_federation_scope_added.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from culture_chat.federation import checks, replay
from culture_chat.server.keys import NodeKey
from culture_chat.server.node import Node
from culture_chat.store import Store
from tests.store_support import EPOCH_A
from tests.test_federation_new_types import Trust, agent

RUN_ID = "odin-bridge.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"
T0 = 1_800_000_000_000


class Origin:
    """A node that signs events with its own key, at a wall clock the test chooses."""

    def __init__(self, name: str, folder: Path):
        self.name, self.key, self.seq = name, NodeKey.load_or_create(folder / f"{name}.key"), 1

    def event(self, etype, sender, data, room=None, *, at: int) -> dict:
        self.seq += 1
        ev = {"v": 1, "id": f"{self.name}.{EPOCH_A}.{self.seq}", "type": etype, "data": data}
        ev.update(hlc={"wall_ms": T0 + at, "logical": 0}, sender=sender)
        if room is not None:
            ev["room"] = room
        ev["sig"] = self.key.sign(ev)
        return ev


def listed(*nodes: str) -> dict:
    return {"mode": "listed", "nodes": list(nodes)}


@pytest.fixture
def world(tmp_path):
    odin, loki = Origin("odin", tmp_path), Origin("loki", tmp_path)
    own = NodeKey.load_or_create(tmp_path / "thor.key")
    store = Store(tmp_path / "thor.db", "thor")
    w = {"store": store, "odin": odin, "loki": loki, "own": own, "path": tmp_path / "thor.db"}
    w["trust"] = Trust({"odin": odin.key, "loki": loki.key})
    w["node"] = Node("thor", store, own)
    yield w
    w["node"].store.close()


def _room_before_thor(w) -> dict[str, dict]:
    """A room of odin's scoped to odin and loki, with a bridge's join, notice and leave."""
    odin, loki, owner = w["odin"], w["loki"], agent("odin-owner")
    scope = listed("odin", "loki")
    create = odin.event("room.create", owner, {"name": "work", "scope": scope}, at=0)
    room = create["id"]
    root = odin.event("message.post", owner, {"text": "root"}, room, at=2)
    data = {"text": "not passed on", "thread": root["id"], "reply_to": root["id"]}
    bridge = agent("odin-bridge")
    return {
        "create": create,
        "owner_join": odin.event("member.join", owner, {}, room, at=1),
        "root": root,
        "join": odin.event("member.join", bridge, {}, room, at=3),
        "notice": odin.event("run.notice", bridge, dict(data, run_id=RUN_ID), room, at=4),
        "leave": odin.event("member.leave", bridge, {"participant": bridge}, room, at=5),
        "loki_post": loki.event("message.post", agent("loki-x"), {"text": "hi"}, room, at=6),
    }


def _offer(w, event, via="loki") -> str:
    """What thor does with an event in a ``scope_added`` replay: store, keep or refuse."""
    try:
        verdict = checks.check(event, w["store"], w["trust"], "thor", w["own"], via=via)
    except checks.Refused as refused:
        room = replay.keepable(w["store"], event, refused, w["trust"], "thor")
        if room is None:
            return refused.code
        w["store"].hold(event, room, via)
        return "kept"
    if verdict is None:
        w["node"].commit(event)
    return verdict or "stored"


def _admit(w, room: str) -> list[tuple[str, str]]:
    refused: list[tuple[str, str]] = []

    def on_refused(via: str, code: str, event: dict, detail: str) -> None:
        refused.append((event["id"], code))

    replay.admit(w["node"], room, w["trust"], on_refused)
    return refused


def test_a_replayed_room_is_kept_aside_until_the_home_nodes_scope_admits_this_node(world):
    events = _room_before_thor(world)
    room = events["create"]["id"]
    order = ["create", "owner_join", "root", "join", "notice", "leave", "loki_post"]
    assert [_offer(world, events[k]) for k in order] == ["kept"] * len(order)
    store = world["store"]
    assert store.get(room) is None and store.room(room) is None  # nothing in the log
    assert _admit(world, room) == []  # nothing admits it yet: still kept, still not stored
    assert store.get(room) is None
    widen = world["odin"].event(
        "room.scope", agent("odin-owner"), {"scope": listed("odin", "loki", "thor")}, room, at=7
    )
    assert _offer(world, widen) == "kept"
    assert _admit(world, room) == []
    for key in order:
        assert store.get(events[key]["id"]) is not None, key  # the notice too: judged at its place
    assert store.get(widen["id"]) is not None
    assert store.held(room) == []  # nothing left aside
    assert store.room(room)["scope"] == listed("odin", "loki", "thor")


def test_kept_events_survive_a_restart_and_are_admitted_after_it(world):
    events = _room_before_thor(world)
    room = events["create"]["id"]
    for event in events.values():
        _offer(world, event)
    world["node"].store.close()
    store = Store(world["path"], "thor")
    world["store"], world["node"] = store, Node("thor", store, world["own"])
    assert store.held_rooms() == [room]
    widen = world["odin"].event(
        "room.scope", agent("odin-owner"), {"scope": listed("odin", "loki", "thor")}, room, at=7
    )
    store.hold(widen, room, "loki")  # kept, then the node stopped before it judged them
    for held_room in store.held_rooms():
        assert _admit(world, held_room) == []
    assert all(store.get(e["id"]) is not None for e in events.values())


def test_a_scope_not_signed_by_the_home_node_or_not_from_the_owner_admits_nothing(world):
    events = _room_before_thor(world)
    room = events["create"]["id"]
    for event in events.values():
        _offer(world, event)
    scope = {"scope": listed("odin", "loki", "thor")}
    forged = world["loki"].event("room.scope", agent("loki-x"), scope, room, at=7)
    assert _offer(world, forged) == "kept"
    not_owner = world["odin"].event("room.scope", agent("odin-bridge"), scope, room, at=8)
    assert _offer(world, not_owner) == "kept"
    assert _admit(world, room) == []
    assert world["store"].get(room) is None


def test_only_a_create_that_leaves_this_node_out_or_a_room_with_a_kept_create_is_kept(world):
    events = _room_before_thor(world)
    assert _offer(world, events["root"]) == "unknown_room"  # no create kept: refused as before
    data = {"name": "x", "scope": listed("loki")}
    no_home = world["odin"].event("room.create", agent("odin-owner"), data, at=0)
    assert _offer(world, no_home) == "out_of_scope"  # its origin is outside its own scope


def test_a_kept_event_whose_origin_was_outside_the_scope_at_its_place_is_refused(world):
    odin, loki, owner = world["odin"], world["loki"], agent("odin-owner")
    create = odin.event("room.create", owner, {"name": "w", "scope": listed("odin")}, at=0)
    room = create["id"]
    early = loki.event("message.post", agent("loki-x"), {"text": "too early"}, room, at=1)
    widen = odin.event("room.scope", owner, {"scope": listed("odin", "loki", "thor")}, room, at=2)
    for event in (create, early, widen):
        world["store"].hold(event, room, "odin")
    assert _admit(world, room) == [(early["id"], "out_of_scope")]
    assert world["store"].get(early["id"]) is None


def test_an_origin_is_judged_by_the_scope_at_the_events_place_in_display_order(world):
    odin, loki, owner = world["odin"], world["loki"], agent("odin-owner")
    create = odin.event(
        "room.create", owner, {"name": "w", "scope": listed("odin", "loki", "thor")}, at=0
    )
    room = create["id"]
    narrow = odin.event("room.scope", owner, {"scope": listed("odin", "thor")}, room, at=10)
    before = loki.event("message.post", agent("loki-x"), {"text": "sent in scope"}, room, at=5)
    after = loki.event("message.post", agent("loki-x"), {"text": "sent outside"}, room, at=15)
    assert _offer(world, create, via="odin") == "stored"
    assert _offer(world, narrow, via="odin") == "stored"
    assert _offer(world, before, via="odin") == "stored"  # late, but loki was in scope then
    assert _offer(world, after, via="odin") == "out_of_scope"


def test_a_room_scope_that_adds_back_a_node_outside_the_scope_is_accepted(world):
    odin, owner = world["odin"], agent("odin-owner")
    create = odin.event("room.create", owner, {"name": "w", "scope": listed("odin", "thor")}, at=0)
    room = create["id"]
    out = odin.event("room.scope", owner, {"scope": listed("odin")}, room, at=1)
    post = odin.event("message.post", owner, {"text": "while thor was out"}, room, at=2)
    back = odin.event("room.scope", owner, {"scope": listed("odin", "thor")}, room, at=3)
    for event in (create, out):
        assert _offer(world, event, via="odin") == "stored"
    assert _offer(world, post, via="odin") == "kept"  # this node is outside the scope now
    assert _offer(world, back, via="odin") == "stored"  # it adds this node: accepted
    assert _admit(world, room) == []
    assert world["store"].get(post["id"]) is not None
