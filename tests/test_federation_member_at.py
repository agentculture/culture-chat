"""A ``run.notice`` or ``room.compaction`` is judged by its sender's membership at its place.

The receiving node takes the bridge and compactor marks on the origin's word; what it checks
is that the sender was a member of the room at the event's place in display order: its latest
``member.join`` or ``member.leave`` this node holds before the event is a join. So a notice
that arrives after the bridge's later ``member.leave`` is stored (it was sent while a member),
and one placed after the leave is refused, whatever the order of arrival.
"""

from __future__ import annotations

import pytest

from culture_chat.federation import checks
from tests.scope_support import RUN_ID, agent, listed, new_world

BRIDGE = agent("odin-bridge")
COMPACTOR = agent("odin-compact")


@pytest.fixture
def world(tmp_path):
    w = new_world(tmp_path)
    yield w
    w["node"].store.close()


def _held_room(w) -> tuple[str, str]:
    """A room thor holds: the bridge and the compactor joined at 3 and left at 5."""
    odin, owner = w["odin"], agent("odin-owner")
    create = odin.event("room.create", owner, {"name": "w", "scope": listed("odin", "thor")}, at=0)
    room = create["id"]
    root = odin.event("message.post", owner, {"text": "root"}, room, at=2)
    events = [create, odin.event("member.join", owner, {}, room, at=1), root]
    for who in (BRIDGE, COMPACTOR):
        events.append(odin.event("member.join", who, {}, room, at=3))
        events.append(odin.event("member.leave", who, {"participant": who}, room, at=5))
    for event in events:
        assert checks.check(event, w["store"], w["trust"], "thor", w["own"], via="odin") is None
        w["node"].commit(event)
    return room, root["id"]


def _judge(w, event) -> str | None:
    try:
        return checks.check(event, w["store"], w["trust"], "thor", w["own"], via="odin")
    except checks.Refused as refused:
        return refused.code


def _notice(w, room: str, root: str, at: int) -> dict:
    data = {"text": "not passed on", "thread": root, "reply_to": root, "run_id": RUN_ID}
    return w["odin"].event("run.notice", BRIDGE, data, room, at=at)


def _compaction(w, room: str, root: str, at: int) -> dict:
    data = {"first": root, "last": root, "model": "gateway-chat", "text": "gist"}
    return w["odin"].event("room.compaction", COMPACTOR, data, room, at=at)


def test_a_notice_sent_while_a_member_is_stored_after_the_later_leave_arrived(world):
    room, root = _held_room(world)
    assert not world["store"].is_member(room, BRIDGE)  # it has left by now
    assert _judge(world, _notice(world, room, root, at=4)) is None
    assert _judge(world, _compaction(world, room, root, at=4)) is None


def test_a_notice_placed_after_the_leave_or_before_the_join_is_refused(world):
    room, root = _held_room(world)
    assert _judge(world, _notice(world, room, root, at=6)) == "not_permitted"
    assert _judge(world, _compaction(world, room, root, at=6)) == "not_permitted"
    # the creation's place is before any join: not a member there
    assert _judge(world, _notice(world, room, root, at=0)) == "not_permitted"


def test_a_member_that_joined_again_is_a_member_after_its_second_join(world):
    room, root = _held_room(world)
    world["node"].commit(world["odin"].event("member.join", BRIDGE, {}, room, at=7))
    assert _judge(world, _notice(world, room, root, at=6)) == "not_permitted"
    assert _judge(world, _notice(world, room, root, at=8)) is None
