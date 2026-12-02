"""A compaction's stretch at its origin and over a link (review items 7 and 10).

At the home node: ``first`` and ``last`` are top-level messages of the room, ``first`` no later
than ``last`` in display order, and the stretch overlaps no compaction the node holds (so two
compact programs never write two compactions over the same messages). A receiving node's side
is in ``tests/test_federation_new_types.py``.
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError
from tests.server_support import compact_rooms, connect, running_node

AGENTS = ("thor-alice", "thor-compact", "thor-compact2")


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def _data(first: str, last: str) -> dict:
    return {"first": first, "last": last, "model": "gateway-chat", "text": "gist"}


def test_the_home_node_refuses_a_thread_reply_bound_and_bounds_out_of_order() -> None:
    with running_node(agents=AGENTS, compactors=("thor-compact",)) as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-compact") as compact:
            room = alice.create_room("work")
            alice.join(room)
            one, two = alice.post(room, "one"), alice.post(room, "two")
            reply = alice.post(room, "a reply", thread=one)
            compact_rooms(node, "thor-compact", [room])
            compact.join(room)
            send = compact.send
            assert _code(send, "room.compaction", _data(one, reply), room=room) == "invalid"
            assert _code(send, "room.compaction", _data(reply, two), room=room) == "invalid"
            assert _code(send, "room.compaction", _data(two, one), room=room) == "invalid"
            assert send("room.compaction", _data(one, two), room=room)


def test_two_compact_programs_never_write_two_compactions_over_one_message() -> None:
    marked = ("thor-compact", "thor-compact2")
    with running_node(agents=AGENTS, compactors=marked) as node:
        with (
            connect(node, "thor-alice") as alice,
            connect(node, "thor-compact") as first,
            connect(node, "thor-compact2") as second,
        ):
            room = alice.create_room("work")
            alice.join(room)
            ids = [alice.post(room, f"m{i}") for i in range(6)]
            for name, who in zip(marked, (first, second), strict=True):
                compact_rooms(node, name, [room])
                who.join(room)
            assert first.send("room.compaction", _data(ids[0], ids[3]), room=room)
            for lo, hi in ((ids[0], ids[3]), (ids[2], ids[5]), (ids[3], ids[3])):
                code = _code(second.send, "room.compaction", _data(lo, hi), room=room)
                assert code == "invalid", (lo, hi)
            assert second.send("room.compaction", _data(ids[4], ids[5]), room=room)
