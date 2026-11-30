"""The origin's checks on a client's ``send``, and presence without anything about runs."""

from __future__ import annotations

import json
import sqlite3

import pytest

from culture_chat.client import ChatError
from tests.server_support import connect, running_node

BOB = {"kind": "agent", "id": "thor-bob"}


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def test_posting_without_joining_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("members-only")
            assert _code(bob.post, room, "hi") == "not_member"


def test_an_unknown_room_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            missing = f"thor.{alice.welcome['epoch']}.999"
            assert _code(alice.join, missing) == "unknown_room"


def test_a_reply_in_a_closed_thread_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("threads")
            alice.join(room)
            root = alice.post(room, "root")
            alice.post(room, "reply", thread=root)
            alice.close_thread(room, root, reason="answered")
            assert _code(alice.post, room, "late", thread=root) == "thread_closed"


def test_only_the_root_sender_or_owner_closes_a_thread() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("closing")
            alice.join(room)
            bob.join(room)
            root = alice.post(room, "mine")
            assert _code(bob.close_thread, room, root) == "not_permitted"


def test_a_room_name_already_held_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            alice.create_room("dup")
            assert _code(alice.create_room, "dup") == "invalid"


def test_a_listed_scope_without_the_home_node_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            scope = {"mode": "listed", "nodes": ["atlas"]}
            assert _code(alice.create_room, "elsewhere", scope=scope) == "invalid"


def test_leaving_for_someone_else_needs_the_owner() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("owned")
            alice.join(room)
            bob.join(room)
            assert _code(bob.leave, room, participant="thor-alice") == "not_permitted"
            alice.leave(room, participant="thor-bob", reason="tidy")
            assert _code(bob.post, room, "still here?") == "not_member"


def test_presence_for_another_participant_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            data = {"participant": BOB, "state": "online"}
            assert _code(alice.send, "presence.update", data) == "not_permitted"


def test_a_malformed_send_is_invalid_and_the_session_stays_open() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            assert _code(alice.send, "message.post", {"text": ""}, room=None) == "invalid"
            assert alice.create_room("still-open")


# -- presence stored by the server has no field about runs (acceptance) ------


def test_presence_with_a_run_field_is_refused() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            me = {"kind": "agent", "id": "thor-alice"}
            for extra in ({"run": "x"}, {"run_id": "x"}, {"active_run": True}):
                data = {"participant": me, "state": "online", **extra}
                assert _code(alice.send, "presence.update", data) == "invalid"


def test_stored_presence_has_no_field_about_runs() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            presence = alice.set_presence("away", status="reading")
            room = alice.create_room("p")
            alice.join(room)
        with connect(node, "thor-bob") as bob:
            bob.set_presence("online")
        db = sqlite3.connect(f"file:{node.state / 'node.db'}?mode=ro", uri=True)
        try:
            columns = {row[1] for row in db.execute("PRAGMA table_info(presence)")}
            assert columns == {"participant", "state", "status", "event_id", "okey"}
            assert not [c for c in columns if "run" in c]
            rows = db.execute("SELECT raw FROM log WHERE type = 'presence.update'").fetchall()
        finally:
            db.close()
        assert rows
        assert presence
        for (raw,) in rows:
            event = json.loads(raw)
            assert set(event) <= {"v", "id", "type", "hlc", "sender", "trace", "data", "sig"}
            assert set(event["data"]) <= {"participant", "state", "status"}
