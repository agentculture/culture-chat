"""An approved person creates a room, and reaches it (owner's decision of 2026-12-02).

The registry in Postgres stays the one source of who may reach a room: the node writes the
creator's grant there, off its event loop, and holds it in its copy until a read that began
after the write has been swapped in (``tests/test_registry_creator.py`` for the copy alone).
Nothing here waits on a sleep: a sign-in of another person returns once a read that began
after it has been swapped in, and that is the synchronisation with the registry.
"""

from __future__ import annotations

import json

import pytest

from culture_chat.client import ChatError
from tests.person_support import (
    ANN,
    BEN,
    PgProxy,
    add_person,
    agent,
    grant,
    open_person,
    person_node,
    received_before_barrier,
    revoke,
    room_with,
    set_state,
    upstream_of,
)
from tests.server_support import READY_TIMEOUT, _read_line, start_node, stop_node

BOT = "thor-annbot"
AGENTS = ("thor-alice", "thor-bob", "thor-web", BOT)
ONLY_THOR = {"scope": {"mode": "listed", "nodes": ["thor"]}}


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def _grants(pg_conn, email: str) -> list[str]:
    rows = pg_conn.execute("SELECT room FROM grants WHERE email = %s", (email,)).fetchall()
    return sorted(r[0] for r in rows)


def _fresh_read(node) -> None:
    """Return once the node's copy holds a read that began after this call."""
    with open_person(node, BEN):
        pass


def test_a_person_creates_a_room_and_sees_joins_and_posts_in_it(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            ann.subscribe()
            room = ann.create_room("anns")
            seen = ann.wait_for(lambda f: f["event"]["id"] == room, timeout=10)
            assert seen["event"]["type"] == "room.create"  # delivered: its own room
            assert seen["event"]["sender"] == {"kind": "person", "email": ANN}
            ann.join(room)
            mine = ann.post(room, "my own room")
            assert received_before_barrier(ann, mine)
            assert [r["id"] for r in ann.rooms()] == [room]
            ann.subscribe([room])
            assert _grants(pg_conn, ANN) == [room]  # sent means the registry holds the grant


def test_the_creators_access_is_the_registrys_rule_for_everyone_else(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            room = ann.create_room("anns")
        with open_person(node, BEN) as ben:
            assert _code(ben.join, room) == "not_permitted"
            assert ben.rooms() == []
        with agent(node) as alice:  # agents are limited by the room's own rules only
            alice.join(room)


def test_the_room_survives_a_refresh_of_the_copy_and_a_restart_of_the_node(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            room = ann.create_room("anns")
            ann.join(room)
            ann.subscribe()
            for _ in range(3):  # reads that began after the write, one after another
                _fresh_read(node)
                assert received_before_barrier(ann, ann.post(room, "still mine"))
        stop_node(node.proc)
        proc = start_node("thor", node.socket, node.state, env={"CULTURE_CHAT_PG_DSN": pg_dsn})
        try:
            json.loads(_read_line(proc, READY_TIMEOUT))
            with open_person(node, ANN) as ann:  # a node with no memory of the grant
                assert [r["id"] for r in ann.rooms()] == [room]
                ann.join(room)
                assert ann.post(room, "after the restart")
        finally:
            stop_node(proc)
            proc.stdout.close()


def test_removing_the_grant_in_the_registry_takes_the_room_from_its_creator(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            room = ann.create_room("anns")
            ann.join(room)
            _fresh_read(node)  # the copy is Postgres's now, not the node's own addition
            revoke(pg_conn, ANN, room)
            _fresh_read(node)
            assert _code(ann.post, room, "no longer") == "not_permitted"
            assert ann.rooms() == []


@pytest.mark.parametrize("state", ["removed", "banned", "invited"])
def test_a_person_who_is_not_approved_loses_the_room_like_any_other(pg_conn, pg_dsn, state) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            room = ann.create_room("anns")
            ann.join(room)
            set_state(pg_conn, ANN, state)
            _fresh_read(node)
            with pytest.raises((ChatError, ConnectionError)):
                ann.post(room, "closed")
        with pytest.raises(ChatError) as refused:
            open_person(node, ANN)
        assert refused.value.code == "suspended"
        set_state(pg_conn, ANN, "approved")  # approved again: the grant row is still there
        with open_person(node, ANN) as ann:
            ann.join(room)


def test_a_person_changes_only_a_room_it_owns_as_an_agent_owner_does(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, alices = room_with(node, "alices")
        grant(pg_conn, ANN, alices)
        with alice, open_person(node, ANN) as ann:
            mine = ann.create_room("anns")
            ann.join(mine)
            ann.join(alices)
            ann.send("room.update", {"topic": "mine"}, room=mine)
            ann.send("room.scope", ONLY_THOR, room=mine)
            assert _code(ann.send, "room.update", {"topic": "x"}, room=alices) == "not_permitted"
            assert _code(ann.send, "room.scope", ONLY_THOR, room=alices) == "not_permitted"
            assert _code(ann.send, "room.compaction", {}, room=mine) in ("not_permitted", "invalid")
            assert _code(ann.create_room, "anns") == "invalid"  # names are the node's, unique


def test_a_person_with_no_grant_for_the_name_still_cannot_use_a_room_by_creating_it(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, alices = room_with(node, "alices")
        with alice, open_person(node, ANN) as ann:
            assert _code(ann.create_room, "alices") == "invalid"
            assert _code(ann.join, alices) == "not_permitted"


def test_a_personal_agent_creates_a_room_for_its_person_who_reaches_it_too(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with person_node(pg_dsn, agents=AGENTS, owners={BOT: ANN}) as node:
        _fresh_read(node)
        with agent(node, BOT) as bot:
            room = bot.create_room("bots")
            bot.join(room)
            assert bot.post(room, "from the bot")
            assert _code(bot.create_room, "bots") == "invalid"
        assert _grants(pg_conn, ANN) == [room]  # the grant is its person's
        with open_person(node, ANN) as ann:
            ann.join(room)
            assert ann.post(room, "the person too")


def test_a_personal_agent_of_a_person_who_is_not_approved_creates_no_room(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN, state="invited")
    add_person(pg_conn, BEN)
    with person_node(pg_dsn, agents=AGENTS, owners={BOT: ANN}) as node:
        _fresh_read(node)
        with agent(node, BOT) as bot:
            assert _code(bot.create_room, "bots") == "not_permitted"
        assert _grants(pg_conn, ANN) == []


def test_a_personal_agent_on_a_node_without_a_database_creates_no_room() -> None:
    with person_node(None, agents=AGENTS, owners={BOT: ANN}) as node:
        with agent(node, BOT) as bot:
            assert _code(bot.create_room, "bots") == "not_permitted"


def test_a_creation_while_postgres_is_away_keeps_the_room_for_its_creator(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    proxy = PgProxy(*upstream_of(pg_dsn))
    try:
        with person_node(proxy.dsn(pg_dsn)) as node:
            with open_person(node, ANN) as ann:
                proxy.stop()  # the registry cannot be written now
                room = ann.create_room("anns")  # the room exists: the node says so
                ann.join(room)
                ann.subscribe()
                assert received_before_barrier(ann, ann.post(room, "on the node's copy"))
        assert _grants(pg_conn, ANN) == []  # the registry never got it
    finally:
        proxy.stop()
