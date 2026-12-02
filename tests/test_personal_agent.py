"""A personal agent uses its person's grants and takes a mention only from that person (t6).

Rule 3 of the four access rules, built for mentions only: version 1 has no direct
messages (design record Decision 4). A personal agent is an agent account the operator
gave an owner (``culture-chat accounts owner``); it signs in as any agent does.
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError
from tests.person_support import (
    ANN,
    WEB,
    add_person,
    agent,
    grant,
    open_person,
    person_node,
    received_before_barrier,
    room_with,
)

BOT = "thor-annbot"
AGENTS = ("thor-alice", "thor-bob", WEB, BOT)
ME = {"kind": "agent", "id": BOT}


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def _node(dsn):
    return person_node(dsn, agents=AGENTS, owners={BOT: ANN})


def test_a_personal_agent_reaches_only_the_rooms_its_person_holds_a_grant_for(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    with _node(pg_dsn) as node:
        alice, granted = room_with(node, "anns")
        other = alice.create_room("not-anns")
        alice.join(other)
        grant(pg_conn, ANN, granted)
        with open_person(node, ANN):  # the copy now holds the grant
            pass
        with alice, agent(node, BOT) as bot:
            assert _code(bot.join, other) == "not_permitted"
            assert _code(bot.create_room, "bots") == "not_permitted"
            bot.join(granted)
            bot.subscribe()
            elsewhere = alice.post(other, "hey bot", mentions=[ME])
            assert not received_before_barrier(bot, elsewhere)
            here = alice.post(granted, "plain words")
            assert received_before_barrier(bot, here)


def test_a_personal_agent_takes_a_mention_only_from_its_person(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with _node(pg_dsn) as node:
        alice, room = room_with(node, "together")
        grant(pg_conn, ANN, room)
        with alice, open_person(node, ANN) as ann, agent(node, BOT) as bot:
            ann.join(room)
            bot.join(room)
            bot.subscribe()
            from_alice = alice.post(room, "bot, do this", mentions=[ME])
            assert not received_before_barrier(bot, from_alice)
            from_ann = ann.post(room, "bot, do that", mentions=[ME])
            assert received_before_barrier(bot, from_ann)


def test_a_personal_agent_on_a_node_without_a_database_reaches_no_room() -> None:
    with person_node(None, agents=AGENTS, owners={BOT: ANN}) as node:
        alice, room = room_with(node, "no-db")
        with alice, agent(node, BOT) as bot:
            assert _code(bot.join, room) == "not_permitted"
            bot.set_presence("online")  # it is signed in; it reaches no room


def test_an_agent_with_no_owner_is_not_limited_by_anyones_grants(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with _node(pg_dsn) as node:
        alice, room = room_with(node, "agents")
        with alice, agent(node, "thor-bob") as bob:
            bob.join(room)
            bob.subscribe()
            mention = alice.post(room, "bob?", mentions=["thor-bob"])
            assert received_before_barrier(bob, mention)


def test_giving_an_open_session_an_owner_closes_it(pg_conn, pg_dsn) -> None:
    from culture_chat.server.accounts import Accounts

    add_person(pg_conn, ANN)
    with person_node(pg_dsn, agents=AGENTS) as node:
        with agent(node, BOT) as bot:
            bot.subscribe()
            Accounts(node.state / "accounts.json").set_owner(BOT, ANN)
            with pytest.raises((ChatError, ConnectionError)) as caught:
                bot.next_event(timeout=10)
            if isinstance(caught.value, ChatError):
                assert caught.value.code == "not_permitted"
