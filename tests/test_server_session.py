"""Acceptance: an agent signs in with the client alone, joins, posts, gets a mention, sets presence.

A real node process on a temporary Unix socket; the real client module; no browser
and no person anywhere in the flow.
"""

from __future__ import annotations

from culture_chat.store import order_key
from tests.server_support import connect, running_node

ALICE = {"kind": "agent", "id": "thor-alice"}
BOB = {"kind": "agent", "id": "thor-bob"}


def test_agent_signs_in_joins_posts_receives_mention_and_publishes_presence() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            assert alice.welcome["participant"] == ALICE
            assert alice.welcome["node"] == "thor"
            room = alice.create_room("general", title="General")
            alice.join(room)
            bob.join(room)
            bob.subscribe()  # default: the rooms bob has joined
            alice.subscribe()

            posted = alice.post(room, "bob, can you look at this?", mentions=["thor-bob"])
            got = bob.wait_for(lambda f: f["event"]["id"] == posted, timeout=10)
            message = got["event"]
            assert message["type"] == "message.post"
            assert message["sender"] == ALICE
            assert message["data"]["mentions"] == [BOB]
            assert message["room"] == room

            presence = bob.set_presence("online", status="looking")
            seen = alice.wait_for(lambda f: f["event"]["id"] == presence, timeout=10)
            assert seen["event"]["type"] == "presence.update"
            assert seen["event"]["data"] == {
                "participant": BOB,
                "state": "online",
                "status": "looking",
            }


def test_mention_reaches_a_participant_subscribed_to_other_rooms() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("ops")
            alice.join(room)
            other = bob.create_room("bobs")
            bob.join(other)
            bob.subscribe(rooms=[other])  # bob does not follow "ops"
            posted = alice.post(room, "ping", mentions=["thor-bob"])
            got = bob.wait_for(lambda f: f["event"]["id"] == posted, timeout=10)
            assert got["event"]["data"]["text"] == "ping"


def test_reply_in_a_thread_and_history_in_display_order() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("design")
            alice.join(room)
            bob.join(room)
            root = alice.post(room, "a question")
            reply = bob.post(room, "an answer", thread=root, reply_to=root)
            later = alice.post(room, "thanks")
            history = bob.history(room)
            ids = [e["id"] for e in history]
            assert ids.index(root) < ids.index(reply) < ids.index(later)
            assert [order_key(e) for e in history] == sorted(order_key(e) for e in history)
            replied = next(e for e in history if e["id"] == reply)
            assert replied["data"]["thread"] == root
            assert {e["type"] for e in history} >= {"room.create", "member.join", "message.post"}


def test_a_repeated_request_gets_the_same_id_and_no_second_event() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("retry")
            alice.join(room)
            first = alice.send("message.post", {"text": "once"}, room=room, request="r-1")
            again = alice.send("message.post", {"text": "once"}, room=room, request="r-1")
            assert first == again
            texts = [e["data"].get("text") for e in alice.history(room)]
            assert texts.count("once") == 1


def test_resubscribe_after_a_position_skips_what_was_processed() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("cursor")
            alice.join(room)
            alice.post(room, "first")
            head = alice.subscribe()
            seen = alice.drain()
            assert any(f["event"]["data"].get("text") == "first" for f in seen)
        with connect(node, "thor-alice") as again:
            assert again.subscribe(after=head) >= head
            assert not [f for f in again.drain() if f["position"] <= head]


def test_the_node_reports_offline_when_a_participants_last_session_ends() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("presence")
            alice.join(room)
            bob.join(room)
            bob.subscribe()
            with connect(node, "thor-alice") as second:
                second.set_presence("online")
            alice.post(room, "still here")  # alice's first session is still open
            alice.close()
            got = bob.wait_for(
                lambda f: f["event"]["type"] == "presence.update"
                and f["event"]["data"]["state"] == "offline",
                timeout=10,
            )
            assert got["event"]["sender"] == {"kind": "node", "node": "thor"}
            assert got["event"]["data"]["participant"] == ALICE
            texts = [e["data"].get("text") for e in bob.history(room)]
            assert "still here" in texts
