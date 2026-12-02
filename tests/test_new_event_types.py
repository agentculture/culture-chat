"""The two new event types at their origin: ``run.notice`` and ``room.compaction`` (t6).

``run.notice`` is accepted only from a bridge identity and never carries a mention;
``room.compaction`` only from an account with the ``compactor`` mark, on the room's home
node. Both need the sender to be a member of the room. A compactor account sends nothing
but a compaction, and the join and leave that make it a member (design record Decisions 9
and 11; the behaviour of both is later work, t20 and the bridge).
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError
from tests.server_support import compact_rooms, connect, running_node

RUN_ID = "thor-alice.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"
AGENTS = ("thor-alice", "thor-bridge", "thor-compact")


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def _node():
    return running_node(agents=AGENTS, bridges=("thor-bridge",), compactors=("thor-compact",))


def _room(alice, name: str = "work") -> tuple[str, str, str]:
    room = alice.create_room(name)
    alice.join(room)
    root = alice.post(room, "a question for the run")
    reply = alice.post(room, "an answer", thread=root)
    return room, root, reply


def _notice(root: str, reply: str) -> dict:
    return {"text": "not passed on", "thread": root, "reply_to": reply, "run_id": RUN_ID}


def _compaction(first: str, last: str) -> dict:
    return {"first": first, "last": last, "model": "gateway-chat", "text": "the gist"}


def test_a_run_notice_from_a_non_member_bridge_is_refused_and_from_a_member_stored() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bridge") as bridge:
            room, root, reply = _room(alice)
            data = _notice(root, reply)
            assert _code(bridge.send, "run.notice", data, room=room) == "not_member"
            bridge.join(room)
            notice = bridge.send("run.notice", data, room=room)
            alice.subscribe([room])
            got = alice.wait_for(lambda f: f["event"]["id"] == notice)
            assert got["event"]["type"] == "run.notice"
            assert got["event"]["sender"] == {"kind": "agent", "id": "thor-bridge"}


def test_a_run_notice_from_an_agent_without_the_bridge_mark_is_refused() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice:
            room, root, reply = _room(alice)
            code = _code(alice.send, "run.notice", _notice(root, reply), room=room)
            assert code == "not_permitted"


def test_a_run_notice_never_carries_a_mention() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bridge") as bridge:
            room, root, reply = _room(alice)
            bridge.join(room)
            data = dict(_notice(root, reply), mentions=[{"kind": "agent", "id": "thor-alice"}])
            assert _code(bridge.send, "run.notice", data, room=room) == "invalid"


def test_a_run_notice_names_messages_of_its_own_room() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bridge") as bridge:
            room, root, reply = _room(alice)
            _, other_root, _ = _room(alice, "elsewhere")
            bridge.join(room)
            data = _notice(other_root, reply)
            assert _code(bridge.send, "run.notice", data, room=room) == "invalid"


def test_a_compaction_from_a_non_member_compactor_is_refused_and_from_a_member_stored() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-compact") as compact:
            room, root, _reply = _room(alice)
            data = _compaction(root, root)  # a room's compaction: top-level messages only
            assert _code(compact.join, room) == "not_permitted"  # a room its mark does not name
            assert _code(compact.send, "room.compaction", data, room=room) == "not_permitted"
            compact_rooms(node, "thor-compact", [room])
            assert _code(compact.send, "room.compaction", data, room=room) == "not_member"
            compact.join(room)
            done = compact.send("room.compaction", data, room=room)
            alice.subscribe([room])
            got = alice.wait_for(lambda f: f["event"]["id"] == done)
            assert got["event"]["type"] == "room.compaction"
            assert got["event"]["data"]["first"] == root


def test_a_compaction_from_an_account_without_the_compactor_mark_is_refused() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bridge") as bridge:
            room, root, reply = _room(alice)
            bridge.join(room)
            for who in (alice, bridge):
                code = _code(who.send, "room.compaction", _compaction(root, reply), room=room)
                assert code == "not_permitted"


def test_a_compactor_account_sends_nothing_but_a_compaction_and_its_membership() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-compact") as compact:
            room, root, _ = _room(alice)
            compact_rooms(node, "thor-compact", [room])
            compact.join(room)
            assert _code(compact.post, room, "hello") == "not_permitted"
            assert _code(compact.create_room, "mine") == "not_permitted"
            assert _code(compact.set_presence, "online") == "not_permitted"
            assert _code(compact.close_thread, room, root) == "not_permitted"
            compact.leave(room)


def test_a_compaction_names_messages_of_its_room() -> None:
    with _node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-compact") as compact:
            room, root, reply = _room(alice)
            compact_rooms(node, "thor-compact", [room])
            compact.join(room)
            data = _compaction(root, room)  # the room's id is not a message
            assert _code(compact.send, "room.compaction", data, room=room) == "invalid"
