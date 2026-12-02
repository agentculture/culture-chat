"""The five query frames of client protocol 2, as an agent asks them (t7, Decision 5).

Raw frames on a real node (``tests/query_support.py``). What a person may and may not see is
``tests/test_queries_access.py``; the links are ``tests/test_queries_peers.py``.
"""

from __future__ import annotations

import json

from culture_chat.client import Client
from culture_chat.protocol.framing import MAX_LINE
from culture_chat.server import queries
from tests.inprocess_support import in_process_node
from tests.query_support import AgentV2, agent_v2, ask, error_of, items, pages
from tests.server_support import connect, running_node


def _room(alice: Client, name: str = "general", **kw) -> str:
    room = alice.create_room(name, **kw)
    alice.join(room)
    return room


# -- threads: a root with no reply is a thread (c23, h21) -------------------------------


def test_threads_returns_a_thread_that_has_a_root_and_no_reply() -> None:
    with running_node() as node, agent_v2(node) as alice:
        room = _room(alice)
        root = alice.post(room, "a question nobody answered")
        found = items(alice, "threads", room=room)
        assert found == [
            {
                "root": root,
                "sender": {"kind": "agent", "id": "thor-alice"},
                "replies": 0,
                "last_ms": found[0]["last_ms"],
                "closed": False,
            }
        ]
        assert found[0]["last_ms"] > 0


def test_a_reply_and_a_close_show_in_the_thread() -> None:
    with running_node() as node, agent_v2(node) as alice:
        room = _room(alice)
        quiet = alice.post(room, "quiet")
        root = alice.post(room, "root")
        reply = alice.post(room, "reply", thread=root)
        again = alice.post(room, "again", thread=root)
        alice.close_thread(room, root, reason="done")
        by_root = {t["root"]: t for t in items(alice, "threads", room=room)}
        assert set(by_root) == {quiet, root}  # a reply is not a root
        assert by_root[quiet]["replies"] == 0
        assert not by_root[quiet]["closed"]
        assert by_root[root]["replies"] == 2
        assert by_root[root]["last_reply"] == again != reply
        assert by_root[root]["closed"] is True
        assert by_root[root]["reason"] == "done"
        assert by_root[root]["last_ms"] >= by_root[quiet]["last_ms"]


def test_started_leaves_out_the_roots_with_no_reply_that_were_never_closed() -> None:
    with running_node() as node, agent_v2(node) as alice:
        room = _room(alice)
        alice.post(room, "quiet")
        answered = alice.post(room, "answered")
        closed = alice.post(room, "closed with no reply")
        alice.post(room, "a reply", thread=answered)
        alice.close_thread(room, closed)
        found = items(alice, "threads", room=room, started=True)
        assert {t["root"] for t in found} == {answered, closed}


def test_threads_of_a_room_do_not_list_another_rooms() -> None:
    with running_node() as node, agent_v2(node) as alice:
        one, two = _room(alice, "one"), _room(alice, "two")
        mine = alice.post(one, "in one")
        alice.post(two, "in two")
        assert [t["root"] for t in items(alice, "threads", room=one)] == [mine]


# -- rooms, members, presence -------------------------------------------------------------


def test_rooms_lists_every_room_with_whether_the_agent_joined() -> None:
    with running_node() as node, agent_v2(node) as alice:
        mine = _room(alice, "mine", title="Mine", topic="Things")
        other = alice.create_room("not-joined")
        alice.send("room.update", {"archived": True}, room=other)
        found = items(alice, "rooms")
        assert found == [
            {
                "id": mine,
                "name": "mine",
                "home": "thor",
                "title": "Mine",
                "topic": "Things",
                "archived": False,
                "joined": True,
                "writable": True,  # an agent with no owner always may
            },
            {
                "id": other,
                "name": "not-joined",
                "home": "thor",
                "archived": True,
                "joined": False,
                "writable": True,
            },
        ]


def test_members_lists_each_participant_with_its_state() -> None:
    with running_node() as node, agent_v2(node) as alice, connect(node, "thor-bob") as bob:
        room = _room(alice)
        bob.join(room)
        bob.leave(room)
        found = items(alice, "members", room=room)
        assert found == [
            {"participant": {"kind": "agent", "id": "thor-alice"}, "state": "joined"},
            {"participant": {"kind": "agent", "id": "thor-bob"}, "state": "left"},
        ]


def test_presence_lists_oneself_and_those_who_share_a_room_and_no_one_else() -> None:
    with running_node(agents=("thor-alice", "thor-bob", "thor-carol")) as node:
        with agent_v2(node) as alice, connect(node, "thor-bob") as bob:
            with connect(node, "thor-carol") as carol:
                shared = _room(alice, "shared")
                bob.join(shared)
                apart = carol.create_room("apart")
                carol.join(apart)
                alice.set_presence("away", status="lunch")
                bob.set_presence("online")
                carol.set_presence("online")
                found = {p["participant"]["id"]: p for p in items(alice, "presence")}
                assert set(found) == {"thor-alice", "thor-bob"}
                assert found["thor-alice"]["state"] == "away"
                assert found["thor-alice"]["status"] == "lunch"
                assert found["thor-bob"]["state"] == "online"
                assert "status" not in found["thor-bob"]


def test_an_agent_that_is_in_no_room_sees_only_itself() -> None:
    with running_node() as node, agent_v2(node) as alice, connect(node, "thor-bob") as bob:
        bob.set_presence("online")
        alice.set_presence("online")
        assert [p["participant"]["id"] for p in items(alice, "presence")] == ["thor-alice"]


def test_a_room_the_node_does_not_hold_is_unknown_to_an_agent() -> None:
    with running_node() as node, agent_v2(node) as alice:
        nothing = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"
        for kind in ("members", "threads"):
            refused = error_of(alice, kind, room=nothing, request="r1")
            assert (refused["code"], refused["request"]) == ("unknown_room", "r1")


# -- bounds -------------------------------------------------------------------------------


def test_pages_hold_at_most_the_limit_and_a_cursor_leads_to_the_rest() -> None:
    with running_node() as node, agent_v2(node) as alice:
        made = [alice.create_room(f"r{n:03d}") for n in range(7)]
        got = pages(alice, "rooms", limit=3)
        assert [len(p["rooms"]) for p in got] == [3, 3, 1]
        assert [r["id"] for p in got for r in p["rooms"]] == made  # creation order, no repeat
        assert all("next" in p for p in got[:-1])
        assert "next" not in got[-1]
        assert len(ask(alice, "rooms")["rooms"]) == 7  # the default is 100


def test_a_page_never_holds_more_than_200_and_a_larger_limit_is_refused() -> None:
    with running_node() as node, agent_v2(node) as alice:
        for limit in (0, 201, "ten", True):
            refused = error_of(alice, "rooms", limit=limit, request="q1")
            assert (refused["code"], refused["request"]) == ("invalid", "q1")
        for n in range(205):
            alice.create_room(f"r{n:03d}")
        first = ask(alice, "rooms", limit=200)
        assert len(first["rooms"]) == 200
        assert first["next"]
        assert len(ask(alice, "rooms", after=first["next"], limit=200)["rooms"]) == 5


def test_a_made_up_cursor_is_not_an_error_and_names_nothing() -> None:
    with running_node() as node, agent_v2(node) as alice:
        _room(alice)
        for cursor in ("not a cursor I was given", "9" * 512):
            assert ask(alice, "rooms", after=cursor)["frame"] == "rooms_page"
        assert error_of(alice, "rooms", after="x" * 513)["code"] == "invalid"


def test_the_answer_echoes_the_request_and_an_unknown_field_is_refused() -> None:
    with running_node() as node, agent_v2(node) as alice:
        assert ask(alice, "rooms", request="mine-1")["request"] == "mine-1"
        refused = error_of(alice, "rooms", request="bad-1", room="x")
        assert (refused["code"], refused["request"]) == ("invalid", "bad-1")
        refused = error_of(alice, "members", request="bad-2")  # no room
        assert refused["code"] == "invalid"
        assert ask(alice, "rooms")["frame"] == "rooms_page"  # the session goes on


# -- version 1 --------------------------------------------------------------------------


def test_a_version_1_client_that_sends_a_query_is_refused_as_an_unknown_frame() -> None:
    with running_node() as node, connect(node, "thor-alice") as alice:
        for kind in ("rooms", "members", "threads", "presence", "peers"):
            alice._write({"frame": kind, "room": "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"})
            refused = alice._until(lambda f: f.get("frame") == "error")
            assert refused["code"] == "invalid", kind
            assert kind in refused["detail"]
        assert alice.create_room("still-open")  # the session goes on


def test_a_welcome_at_protocol_2_still_names_the_protocol() -> None:
    with running_node() as node, agent_v2(node) as alice:
        assert alice.welcome["protocol"] == 2


def test_no_one_sends_an_answer_frame() -> None:
    with running_node() as node, agent_v2(node) as alice:
        for kind in ("rooms_page", "members_page", "threads_page", "presence_page", "peers_page"):
            assert error_of(alice, kind)["code"] == "invalid", kind


# -- the frame limit ----------------------------------------------------------------------

WIDE = "\U0001d538"  # 4 bytes in UTF-8: the longest title and topic the schema allows


def test_the_largest_page_of_rooms_the_schema_allows_fits_one_frame() -> None:
    with running_node() as node, agent_v2(node) as alice:
        for n in range(200):
            alice.create_room(f"r{n:03d}", title=WIDE * 200, topic=WIDE * 1000)
        alice._write({"frame": "rooms", "limit": 200})
        alice._until(lambda f: f.get("frame") == "rooms_page")  # it was read: under 1 MiB
        assert len(json.dumps(ask(alice, "rooms", limit=200), ensure_ascii=False)) < MAX_LINE
        assert alice.create_room("still-open")


def test_a_page_over_the_byte_budget_is_cut_and_the_rest_is_on_the_next_page(monkeypatch) -> None:
    monkeypatch.setattr(queries, "ANSWER_BYTES", 5_000)
    with in_process_node([]) as node:
        with AgentV2.connect(
            "thor-alice", node.secrets["thor-alice"], socket_path=node.socket
        ) as a:
            made = [
                a.create_room(f"r{n:03d}", title=WIDE * 200, topic=WIDE * 100) for n in range(9)
            ]
            got = pages(a, "rooms", limit=200)
            assert len(got) > 2
            assert all(0 < len(p["rooms"]) < 9 for p in got)
            assert all(len(json.dumps(p, ensure_ascii=False).encode()) <= 5_000 for p in got)
            assert [r["id"] for p in got for r in p["rooms"]] == made
