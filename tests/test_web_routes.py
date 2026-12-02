"""The routes that prove the transport: who am I, the rooms, a post, and one event stream.

Each goes through the web program's one node session for the signed-in person; the node
decides what the person may see and do (``docs/protocol/client-v2.md``).
"""

from __future__ import annotations

import json

from tests.person_support import ANN, add_person, agent, grant, open_person, room_with
from tests.web_support import Stream, build, call, exchange, person_headers, sign_in, web_on_node


def test_who_am_i_and_the_rooms_the_person_may_see(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        hidden = alice.create_room("hidden")
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        assert call(web, "GET", "/api/me", ANN, cookie).json() == {
            "person": ANN,
            "proof": "private_network",
        }
        resp = call(web, "GET", "/api/rooms", ANN, cookie)
        assert resp.status == 200
        assert resp.header("Content-Type").startswith("application/json")
        ids = [r["id"] for r in resp.json()["rooms"]]
        assert room in ids
        assert hidden not in ids


def test_a_post_is_sent_as_the_person_and_a_refusal_carries_the_nodes_code(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        other = alice.create_room("other")
        add_person(pg_conn, ANN, rooms=(room,))
        with open_person(node, ANN) as ann:
            ann.join(room)
        alice.subscribe(rooms=[room])
        cookie = sign_in(web, ANN)
        resp = call(web, "POST", "/api/messages", ANN, cookie, {"room": room, "text": "hello"})
        assert resp.status == 200, resp.body
        event_id = resp.json()["id"]
        found = alice.wait_for(lambda f: f["event"]["id"] == event_id)
        assert found["event"]["sender"] == {"kind": "person", "email": ANN}
        assert found["event"]["data"]["text"] == "hello"
        resp = call(web, "POST", "/api/messages", ANN, cookie, {"room": other, "text": "x"})
        assert resp.status == 403
        assert resp.json()["error"] == "not_permitted"


def test_a_malformed_post_is_refused_before_the_node(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn, tap=True) as (node, web, tap):
        _alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        before = len(tap.frames())
        for body in ({"room": room}, {"text": "x"}, {"room": room, "text": 3}, [1]):
            resp = call(web, "POST", "/api/messages", ANN, cookie, body)
            assert resp.status == 400, body
        bad_json = person_headers(ANN, cookie) + [
            ("Content-Type", "application/json"),
            ("Content-Length", "3"),
        ]
        assert exchange(web.socket, build("POST", "/api/messages", bad_json, b"{x}")).status == 400
        form = person_headers(ANN, cookie) + [
            ("Content-Type", "application/x-www-form-urlencoded"),
            ("Content-Length", "6"),
        ]
        raw = build("POST", "/api/messages", form, b"text=x")
        assert exchange(web.socket, raw).status == 415
        assert tap.frames()[before:] == []
        assert call(web, "GET", "/api/messages", ANN, cookie).status == 405
        assert call(web, "GET", "/no/such/route", ANN, cookie).status == 404


def test_one_stream_carries_the_events_of_eight_rooms(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice = agent(node)
        rooms = [alice.create_room(f"room{i}") for i in range(8)]
        add_person(pg_conn, ANN)
        for room in rooms:
            grant(pg_conn, ANN, room)
            alice.join(room)
        cookie = sign_in(web, ANN)
        with open_person(node, ANN) as ann_direct:
            for room in rooms:
                ann_direct.join(room)
        stream = Stream(web, ANN, cookie)
        try:
            assert stream.head() == 200
            name, data = stream.next()
            assert name == "ready"
            for i, room in enumerate(rooms):
                alice.post(room, f"to room {i}")
            seen = stream.chat_until("to room 7")
            posts = [e for e in seen if e["type"] == "message.post"]
            assert [e["room"] for e in posts] == rooms
        finally:
            stream.close()


def test_the_stream_carries_positions_as_event_ids(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        with open_person(node, ANN) as ann:
            ann.join(room)
        cookie = sign_in(web, ANN)
        stream = Stream(web, ANN, cookie)
        try:
            stream.head()
            assert stream.next()[0] == "ready"
            alice.post(room, "one")
            name, data = stream.next()
            while json.loads(data)["event"]["type"] != "message.post":
                name, data = stream.next()
            frame = json.loads(data)
            assert name == "chat"
            assert frame["position"] > 0
            assert frame["event"]["data"]["text"] == "one"
        finally:
            stream.close()
