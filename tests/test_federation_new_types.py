"""The new types over a link: refused when their sender could not have sent them at its origin.

A receiving node cannot read its neighbour's accounts file, so it takes the bridge and
compactor marks on the origin's word, as it does for run output today. What it can check
it does (``federation/checks.py``): the sender is an agent, not a person or a node; it was a
member of the room at the event's place in display order (``tests/test_federation_member_at.py``);
a compaction comes from the room's home node. An
event of a type this node does not know is still stored (the link protocol stays 1).
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from culture_chat.federation import checks
from culture_chat.server.keys import NodeKey
from culture_chat.server.rules import Asker, Refusal, check
from culture_chat.store import Store
from tests.store_support import EPOCH_A

RUN_ID = "odin-bridge.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"
SCOPE = {"mode": "listed", "nodes": ["odin", "loki", "thor"]}


class Trust:
    """The part of a trust list the checks read: each trusted node's public key."""

    def __init__(self, keys: dict[str, NodeKey]):
        self.keys = keys

    def key_of(self, node: str) -> str | None:
        key = self.keys.get(node)
        return key.public_b64 if key else None


class Origin:
    """A node that signs events with its own key and a rising sequence."""

    def __init__(self, name: str, folder: Path):
        self.name, self.key, self.seq = name, NodeKey.load_or_create(folder / f"{name}.key"), 1

    def event(self, etype: str, sender: dict, data: dict, room: str | None = None) -> dict:
        self.seq += 1
        ev = {"v": 1, "id": f"{self.name}.{EPOCH_A}.{self.seq}", "type": etype, "data": data}
        ev.update(hlc={"wall_ms": int(time.time() * 1000), "logical": 0}, sender=sender)
        if room is not None:
            ev["room"] = room
        ev["sig"] = self.key.sign(ev)
        return ev


def agent(mesh_id: str) -> dict:
    return {"kind": "agent", "id": mesh_id}


@pytest.fixture
def world(tmp_path):
    """thor's store holding a room homed on odin, with odin's bridge and compactor joined."""
    odin, loki = Origin("odin", tmp_path), Origin("loki", tmp_path)
    own = NodeKey.load_or_create(tmp_path / "thor.key")
    store = Store(tmp_path / "thor.db", "thor")
    trust = Trust({"odin": odin.key, "loki": loki.key})
    create = odin.event("room.create", agent("odin-owner"), {"name": "work", "scope": SCOPE})
    room = create["id"]
    events = [create]
    for who in ("odin-bridge", "odin-compact"):
        events.append(odin.event("member.join", agent(who), {}, room))
    events.append(loki.event("member.join", agent("loki-compact"), {}, room))
    post = odin.event("message.post", agent("odin-owner"), {"text": "root"}, room)
    events.append(post)
    for ev in events:
        assert checks.check(ev, store, trust, "thor", own) is None
        store.append(ev)
    yield {"store": store, "trust": trust, "own": own, "odin": odin, "loki": loki}
    store.close()


def _judge(world, event) -> str | None:
    try:
        return checks.check(event, world["store"], world["trust"], "thor", world["own"])
    except checks.Refused as refused:
        return refused.code


def _notice(world) -> dict:
    root = _messages(world)[0]
    return {"text": "not passed on", "thread": root, "reply_to": root, "run_id": RUN_ID}


def _messages(world) -> list[str]:
    return [
        s.event["id"]
        for s in world["store"].iter_log(0, 10**6)
        if s.event["type"] == "message.post"
    ]


def _room(world) -> str:
    return world["store"].room_by_name("work")["id"]


def test_a_run_notice_from_a_member_agent_of_its_origin_is_stored(world) -> None:
    ev = world["odin"].event("run.notice", agent("odin-bridge"), _notice(world), _room(world))
    assert _judge(world, ev) is None


def test_a_run_notice_from_a_person_or_a_non_member_is_refused(world) -> None:
    person = {"kind": "person", "email": "ann@example.com"}
    ev = world["odin"].event("run.notice", person, _notice(world), _room(world))
    assert _judge(world, ev) == "invalid"  # the schema names an agent as its sender
    ev = world["odin"].event("run.notice", agent("odin-stranger"), _notice(world), _room(world))
    assert _judge(world, ev) == "not_permitted"


def test_a_compaction_from_the_home_node_and_a_member_is_stored(world) -> None:
    first = _messages(world)[0]
    data = {"first": first, "last": first, "model": "gateway-chat", "text": "gist"}
    ev = world["odin"].event("room.compaction", agent("odin-compact"), data, _room(world))
    assert _judge(world, ev) is None


def test_a_compaction_from_another_node_a_person_or_a_non_member_is_refused(world) -> None:
    first = _messages(world)[0]
    data = {"first": first, "last": first, "model": "gateway-chat", "text": "gist"}
    room = _room(world)
    away = world["loki"].event("room.compaction", agent("loki-compact"), data, room)
    assert _judge(world, away) == "not_home"
    person = {"kind": "person", "email": "ann@example.com"}
    for sender, code in (
        (person, "invalid"),  # the schema names an agent as its sender
        ({"kind": "node", "node": "odin"}, "invalid"),
        (agent("odin-stranger"), "not_permitted"),
    ):
        ev = world["odin"].event("room.compaction", sender, data, room)
        assert _judge(world, ev) == code, sender


def test_a_type_this_node_does_not_know_is_still_stored(world) -> None:
    ev = world["odin"].event("room.pinned", agent("odin-owner"), {"what": "x"}, _room(world))
    assert _judge(world, ev) is None


def test_a_node_creates_a_compaction_only_for_a_room_homed_on_it(world) -> None:
    store, room = world["store"], _room(world)
    first = _messages(world)[0]
    data = {"first": first, "last": first, "model": "gateway-chat", "text": "gist"}
    compactor = Asker(agent("thor-compact"), is_compactor=lambda: True)
    with pytest.raises(Refusal) as caught:
        check(store, "thor", compactor, "room.compaction", room, data)
    assert caught.value.code == "not_permitted"
    assert "home" in caught.value.detail


def _compaction(first: str, last: str) -> dict:
    return {"first": first, "last": last, "model": "gateway-chat", "text": "gist"}


def test_a_receiver_takes_a_compaction_whose_bounds_it_does_not_hold(world) -> None:
    first = _messages(world)[0]
    later = f"odin.{first.split('.')[1]}.999"  # a message thor does not hold (yet)
    ev = world["odin"].event("room.compaction", agent("odin-compact"), _compaction(first, later),
                             _room(world))  # fmt: skip
    assert _judge(world, ev) is None


def test_a_receiver_refuses_bounds_it_holds_that_cannot_be_a_stretch(world) -> None:
    first = _messages(world)[0]
    odin, room = world["odin"], _room(world)
    reply = odin.event("message.post", agent("odin-owner"), {"text": "r", "thread": first}, room)
    world["store"].append(reply)
    second = odin.event("message.post", agent("odin-owner"), {"text": "two"}, room)
    world["store"].append(second)
    for lo, hi in ((first, reply["id"]), (second["id"], first)):
        ev = odin.event("room.compaction", agent("odin-compact"), _compaction(lo, hi), room)
        assert _judge(world, ev) == "invalid", (lo, hi)
