"""A grant carries a level; ``read`` sees a room and sends nothing into it (owner's decision of
2026-12-02, ``docs/protocol/client-v2.md`` "Who may reach what").

A real node with Postgres. Nothing waits on a sleep: a sign-in of another person returns once a
read that began after it has been swapped in (that is the node's own guarantee), and a person's
own events are read back up to a barrier event of its own (``received_before_barrier``).
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError
from culture_chat.query_client import QueryClient
from tests.person_support import (
    ANN,
    BEN,
    WEB,
    add_person,
    agent,
    grant,
    open_person,
    person_node,
    received_before_barrier,
    room_with,
    set_level,
)

ALICE, BOT = "thor-alice", "thor-annbot"
AGENTS = (ALICE, "thor-bob", WEB, BOT)
READ, WRITE = "read", "write"
READ_ONLY = "read-only"
NOT_PERMITTED = "not_permitted"


def _node(dsn):
    return person_node(dsn, agents=AGENTS, owners={BOT: ANN})


def _error(fn, *args, **kw) -> ChatError:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value


def _query(node, name: str) -> QueryClient:
    return QueryClient.connect(name, node.secrets[name], socket_path=node.socket, timeout=10.0)


def _fresh_read(node) -> None:
    """Return once the node's copy holds a read that began after this call."""
    with open_person(node, BEN):
        pass


def _setup(pg_conn, node, level: str):
    """Alice's room, Ann (a person) granted at ``level``, and the copy refreshed."""
    alice, room = room_with(node, "levels")
    grant(pg_conn, ANN, room, level)
    _fresh_read(node)
    return alice, room


def test_a_reader_follows_a_room_by_joining_and_receives_what_is_said(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        alice, room = _setup(pg_conn, node, READ)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)  # membership is how a session follows; it is not a message
            ann.subscribe()
            said = alice.post(room, "for the readers")
            assert received_before_barrier(ann, said)
            assert [r["id"] for r in ann.rooms()] == [room]
            assert ann.members(room)  # the query frames work for a reader too
            ann.leave(room)  # and a reader stops following the same way


def test_a_reader_may_not_post_reply_or_post_in_a_thread(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        alice, room = _setup(pg_conn, node, READ)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            root = alice.post(room, "a root")
            refused = [
                _error(ann.post, room, "hello"),
                _error(ann.post, room, "a reply", reply_to=root),
                _error(ann.post, room, "in a thread", thread=root),
            ]
            assert {e.code for e in refused} == {NOT_PERMITTED}
            assert all(READ_ONLY in e.detail for e in refused)


def test_a_reader_may_not_close_a_thread_or_change_a_room(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            room = ann.create_room("anns")  # the creator holds write
            ann.join(room)
            root = ann.post(room, "my root")
            set_level(pg_conn, ANN, room, READ)  # downgraded: she still owns the room
            _fresh_read(node)
            refused = [
                _error(ann.close_thread, room, root),
                _error(ann.send, "room.update", {"title": "New"}, room=room),
                _error(
                    ann.send,
                    "room.scope",
                    {"scope": {"mode": "listed", "nodes": ["thor"]}},
                    room=room,
                ),
            ]
            assert {e.code for e in refused} == {NOT_PERMITTED}
            assert all(READ_ONLY in e.detail for e in refused)


def test_a_downgraded_owner_may_not_remove_another_participant(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        with open_person(node, ANN) as ann, agent(node) as alice:
            room = ann.create_room("anns")
            alice.join(room)
            set_level(pg_conn, ANN, room, READ)
            _fresh_read(node)
            refused = _error(ann.leave, room, participant=ALICE)
            assert refused.code == NOT_PERMITTED
            assert READ_ONLY in refused.detail


def test_a_writer_does_everything_a_grant_allowed_before(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        alice, room = _setup(pg_conn, node, WRITE)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            root = ann.post(room, "a root")
            assert ann.post(room, "a reply", reply_to=root)
            assert ann.close_thread(room, root)


def test_the_creator_of_a_room_holds_write_on_it(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with _node(pg_dsn) as node, open_person(node, ANN) as ann:
        room = ann.create_room("anns")
        ann.join(room)
        assert ann.post(room, "mine")
        row = pg_conn.execute("SELECT level FROM grants WHERE room = %s", (room,)).fetchone()
        assert row == (WRITE,)
        assert [(r["id"], r["writable"]) for r in ann.rooms()] == [(room, True)]


def test_a_change_of_level_takes_effect_on_the_open_session(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        alice, room = _setup(pg_conn, node, WRITE)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            ann.subscribe()
            assert ann.post(room, "while I may")
            set_level(pg_conn, ANN, room, READ)
            _fresh_read(node)
            assert _error(ann.post, room, "now I may not").code == NOT_PERMITTED
            assert received_before_barrier(ann, alice.post(room, "still delivered"))
            set_level(pg_conn, ANN, room, WRITE)
            _fresh_read(node)
            assert ann.post(room, "and again")


def test_the_rooms_query_tells_the_asker_whether_it_may_write(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        alice, reading = _setup(pg_conn, node, READ)
        with alice:
            writing = alice.create_room("writing")
            grant(pg_conn, ANN, writing, WRITE)
            _fresh_read(node)
            with open_person(node, ANN) as ann:
                assert {r["id"]: r["writable"] for r in ann.rooms()} == {
                    reading: False,
                    writing: True,
                }
            with _query(node, ALICE) as asking:  # an agent with no owner always may
                assert {r["id"]: r["writable"] for r in asking.rooms()}[reading] is True


def test_a_personal_agent_is_held_to_its_persons_level(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        alice, room = _setup(pg_conn, node, READ)
        with alice, _query(node, BOT) as bot:
            bot.join(room)
            bot.subscribe()
            assert received_before_barrier(bot, alice.post(room, "read along"))
            refused = _error(bot.post, room, "I speak for Ann")
            assert refused.code == NOT_PERMITTED
            assert READ_ONLY in refused.detail
            assert {r["id"]: r["writable"] for r in bot.rooms()} == {room: False}
            set_level(pg_conn, ANN, room, WRITE)
            _fresh_read(node)
            assert bot.post(room, "now I may")


def test_a_room_the_person_cannot_see_is_not_told_apart_from_one_that_does_not_exist(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with _node(pg_dsn) as node:
        alice, hidden = room_with(node, "hidden")
        with alice, open_person(node, ANN) as ann:
            unseen = _error(ann.post, hidden, "hello")
            absent = _error(ann.post, "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.7", "hello")
            assert (unseen.code, unseen.detail) == (absent.code, absent.detail)
            assert READ_ONLY not in unseen.detail
