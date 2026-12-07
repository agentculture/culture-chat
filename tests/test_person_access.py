"""A person reaches a room only through a grant: on every delivery path and every send (t6).

Rule 2 of the four access rules (culture-agents spec 2026-11-30 c8; design record
Decision 4): a room is denied unless granted per email, and a removed grant stops delivery.
Non-delivery is proven with the person's own barrier event (``received_before_barrier``),
never with a timeout. A fresh sign-in waits for a read of the registry that started after
it, so after one the node's copy holds a change made before it.
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError
from tests.person_support import (
    ANN,
    add_person,
    agent,
    grant,
    open_person,
    person_node,
    received_before_barrier,
    revoke,
    room_with,
)


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def test_a_person_mentioned_in_a_room_without_a_grant_receives_nothing(pg_conn, pg_dsn) -> None:
    """The mention itself is refused where it is made (``tests/test_mention_known.py``), and
    nothing else of the room reaches the person."""
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, secret = room_with(node, "secret")
        with alice, open_person(node, ANN) as ann:
            ann.subscribe()
            mention = [{"kind": "person", "email": ANN}]
            assert _code(alice.post, secret, "ann, look", mentions=mention) == "invalid"
            plain = alice.post(secret, "not for ann")
            assert not received_before_barrier(ann, plain)


def test_a_subscribe_after_a_grant_is_removed_sends_no_history_of_that_room(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node, "was-mine")
        grant(pg_conn, ANN, room)
        with alice:
            with open_person(node, ANN) as ann:
                ann.join(room)
                own = ann.post(room, "my own words")
            alice.post(room, "for ann", mentions=[{"kind": "person", "email": ANN}])
            alice.post(room, "plain")
            revoke(pg_conn, ANN, room)
            with open_person(node, ANN) as ann:  # its sign-in read the registry after revoke
                ann.subscribe(after=0)
                replay = [f["event"] for f in ann.drain()]
                assert own in [e["id"] for e in alice.history(room)]  # there was her history
                assert not [e for e in replay if e.get("room") == room or e["id"] == room]
                assert _code(ann.subscribe, [room]) == "not_permitted"


def test_presence_that_would_reveal_a_room_without_a_grant_is_not_sent(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node, "shared-once")
        grant(pg_conn, ANN, room)
        with alice, agent(node, "thor-bob") as bob:
            bob.join(room)
            with open_person(node, ANN) as ann:
                ann.join(room)
            revoke(pg_conn, ANN, room)
            with open_person(node, ANN) as ann:  # still a member, no longer granted
                ann.subscribe()
                seen = bob.set_presence("away", status="busy")
                assert not received_before_barrier(ann, seen)


def test_a_person_still_receives_a_mention_and_presence_in_a_granted_room(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node, "open-to-ann")
        grant(pg_conn, ANN, room)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            ann.subscribe()
            mention = alice.post(room, "ann?", mentions=[{"kind": "person", "email": ANN}])
            assert received_before_barrier(ann, mention)
            seen = alice.set_presence("away")
            assert received_before_barrier(ann, seen)


def test_a_person_joins_and_posts_only_where_granted(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, granted = room_with(node, "granted")
        other = alice.create_room("not-granted")
        grant(pg_conn, ANN, granted)
        with alice, open_person(node, ANN) as ann:
            assert _code(ann.join, other) == "not_permitted"
            assert _code(ann.post, other, "hi") == "not_permitted"
            missing = f"thor.{ann.welcome['epoch']}.9999"
            assert _code(ann.join, missing) == "not_permitted"  # the same answer: no leak
            ann.join(granted)
            root = ann.post(granted, "a root")
            ann.post(granted, "a reply", thread=root)
            ann.post(granted, "an answer", reply_to=root)
            ann.close_thread(granted, root)
            ann.leave(granted)


def test_a_person_never_changes_a_room_it_does_not_own(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node, "alices")
        grant(pg_conn, ANN, room)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)  # creating a room is allowed now: tests/test_person_creates_room.py
            assert _code(ann.send, "room.update", {"topic": "mine"}, room=room) == "not_permitted"
            scope = {"scope": {"mode": "listed", "nodes": ["thor"]}}
            assert _code(ann.send, "room.scope", scope, room=room) == "not_permitted"


def test_a_person_never_sends_a_new_type(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node, "runs")
        grant(pg_conn, ANN, room)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            root = ann.post(room, "root")
            notice = {"text": "x", "thread": root, "reply_to": root}
            notice["run_id"] = "thor-alice.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"
            assert _code(ann.send, "run.notice", notice, room=room) == "not_permitted"
            compaction = {"first": root, "last": root, "model": "m", "text": "t"}
            assert _code(ann.send, "room.compaction", compaction, room=room) == "not_permitted"


def test_a_removed_grant_stops_a_mention_on_an_open_session(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node, "closing")
        grant(pg_conn, ANN, room)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            ann.subscribe()
            revoke(pg_conn, ANN, room)
            with open_person(node, ANN):  # returns once the copy holds the revoke
                pass
            mention = [{"kind": "person", "email": ANN}]
            assert _code(alice.post, room, "ann?", mentions=mention) == "invalid"
            plain = alice.post(room, "after the grant was removed")
            assert not received_before_barrier(ann, plain)
