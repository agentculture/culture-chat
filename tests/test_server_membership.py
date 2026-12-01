"""Delivery follows a participant's current membership, read for every event (a real node).

A participant removed from a room receives the ``member.leave`` that removes it and
no event of that room after it, whether its subscription named the room or not, and
no presence of someone it no longer shares a room with. To prove that something was
*not* delivered without sleeping, the removed participant then sends an event of its
own: a session's events arrive in log order, so whatever was not delivered before
that event's echo never will be.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from culture_chat.store import Store
from tests.server_support import connect, running_node
from tests.store_support import AGENT, OTHER, event, node_start, room_create

BOB = {"kind": "agent", "id": "thor-bob"}


def _types_until_own_echo(client) -> list[str]:
    """The event types the client received, up to and including the echo of its own event."""
    echo = client.set_presence("online", status="probe")
    got = [f["event"] for f in client.drain()]
    assert echo in [e["id"] for e in got]
    return [e["type"] for e in got[: [e["id"] for e in got].index(echo)]]


@pytest.mark.parametrize("named", [True, False], ids=["rooms-named", "default-rooms"])
def test_a_removed_member_receives_its_leave_and_nothing_of_the_room_after_it(named) -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("private")
            alice.join(room)
            bob.join(room)
            bob.subscribe(rooms=[room] if named else None)
            bob.drain()
            removal = alice.leave(room, participant="thor-bob", reason="removed")
            alice.post(room, "secret after the removal")
            alice.send("room.update", {"topic": "also secret"}, room=room)
            types = _types_until_own_echo(bob)
            assert types == ["member.leave"]
            history_ids = [e["id"] for e in alice.history(room)]
            assert removal in history_ids


def test_presence_stops_once_no_room_is_shared() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("shared")
            alice.join(room)
            bob.join(room)
            bob.subscribe(rooms=[room])
            seen = alice.set_presence("online", status="before")
            assert bob.wait_for(lambda f: f["event"]["id"] == seen, timeout=10)
            bob.drain()
            alice.leave(room, participant="thor-bob")
            alice.set_presence("away", status="after")
            assert _types_until_own_echo(bob) == ["member.leave"]


def test_a_member_who_rejoins_receives_the_room_again() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("again")
            alice.join(room)
            bob.join(room)
            bob.subscribe(rooms=[room])
            bob.leave(room)
            bob.join(room)
            posted = alice.post(room, "welcome back")
            assert bob.wait_for(lambda f: f["event"]["id"] == posted, timeout=10)


# -- the store keeps membership in memory -------------------------------------


def _statements(store: Store) -> list[str]:
    seen: list[str] = []
    store._conn.set_trace_callback(seen.append)  # a test reaches in to count queries
    return seen


def test_membership_reads_after_the_first_use_issue_no_query(tmp_path: Path) -> None:
    store = Store(tmp_path / "n.db", "thor")
    try:
        store.append(node_start())
        room = room_create(2)
        store.append(room)
        rid = room["id"]
        store.append(event("member.join", 3, {}, room=rid))
        assert store.is_member(rid, AGENT)  # loads the cache
        seen = _statements(store)
        assert store.is_member(rid, AGENT)
        assert not store.is_member(rid, OTHER)
        assert store.rooms_of(AGENT) == {rid}
        assert not seen
    finally:
        store.close()


def test_membership_in_memory_follows_join_leave_late_arrival_and_rebuild(tmp_path: Path) -> None:
    store = Store(tmp_path / "n.db", "thor")
    try:
        store.append(node_start())
        room = room_create(2)
        store.append(room)
        rid = room["id"]
        assert store.rooms_of(AGENT) == set()
        store.append(event("member.join", 3, {}, room=rid, wall_ms=1764504000010))
        assert store.rooms_of(AGENT) == {rid}
        leave = {"participant": AGENT}
        store.append(event("member.leave", 4, leave, room=rid, wall_ms=1764504000020))
        assert not store.is_member(rid, AGENT)
        # a join that sorts before the leave arrives late: the leave still wins
        store.append(event("member.join", 5, {}, room=rid, wall_ms=1764504000015))
        assert not store.is_member(rid, AGENT)
        store.append(event("member.join", 6, {}, room=rid, sender=OTHER))
        store.rebuild_projections()
        assert store.rooms_of(OTHER) == {rid}
        assert store.rooms_of(AGENT) == set()
    finally:
        store.close()


def test_a_failed_append_leaves_membership_in_memory_unchanged(tmp_path: Path) -> None:
    store = Store(tmp_path / "n.db", "thor")
    try:
        store.append(node_start())
        room = room_create(2)
        store.append(room)
        rid = room["id"]
        assert not store.is_member(rid, AGENT)
        store._conn.execute(  # a test reaches in to make the next write fail
            "CREATE TRIGGER fail BEFORE INSERT ON members BEGIN SELECT RAISE(ABORT, 'no'); END"
        )
        join = event("member.join", 3, {}, room=rid)
        with pytest.raises(sqlite3.DatabaseError):
            store.append(join)
        assert not store.is_member(rid, AGENT)
    finally:
        store.close()
