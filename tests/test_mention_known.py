"""A mention must name someone the node knows; a closed thread is not closed twice.

Found by a live tester on a real node: a post that mentioned an agent or a person the node did
not hold was accepted, and the name went into the signed log; a second ``thread.close`` of one
thread was stored as a second event. Both are refused now, with the reason, where the event is
created. A known name that is merely not reached (a person with no grant for the room) is
still accepted and sent nothing: ``tests/test_person_access.py``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from culture_chat.client import ChatError
from culture_chat.server import mentions
from culture_chat.server.accounts import AccountsFileError
from tests.person_support import ANN, BEN, add_person, open_person, person_node, room_with


def _refused(fn, *args, **kw) -> ChatError:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value


def _texts(client, room: str) -> list[str]:
    return [e["data"].get("text", "") for e in client.history(room) if e["type"] == "message.post"]


def test_a_mention_of_an_agent_the_node_does_not_hold_is_refused_with_the_reason() -> None:
    with person_node(None) as node:
        alice, room = room_with(node)
        with alice:
            unknown = _refused(alice.post, room, "you there?", mentions=["thor-nobody"])
            assert unknown.code == "invalid"
            assert "thor-nobody" in unknown.detail
            assert "this node (thor) holds no agent account of that name" in unknown.detail
            elsewhere = _refused(alice.post, room, "you there?", mentions=["odin-bob"])
            assert elsewhere.code == "invalid"
            assert "starts with neither this node's (thor)" in elsewhere.detail
            # an account of this node is known, in the room or not
            alice.post(room, "bob?", mentions=["thor-bob"])
            assert _texts(alice, room) == ["bob?"]


def test_a_mention_of_a_person_the_registry_does_not_hold_is_refused(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node)
        with open_person(node, ANN):
            pass  # a sign-in waits for a read of the registry: the node's copy holds ann now
        with alice:
            unknown = _refused(
                alice.post, room, "ben?", mentions=[{"kind": "person", "email": BEN}]
            )
            assert unknown.code == "invalid"
            assert f"the mention of {BEN}: the registry of people holds no such person" in (
                unknown.detail
            )
            # a person the registry holds is known, with a grant for the room or without one
            alice.post(room, "ann?", mentions=[{"kind": "person", "email": ANN}])
            assert _texts(alice, room) == ["ann?"]


def test_a_node_with_no_database_holds_no_person_to_mention() -> None:
    with person_node(None) as node:
        alice, room = room_with(node)
        with alice:
            refused = _refused(
                alice.post, room, "ann?", mentions=[{"kind": "person", "email": ANN}]
            )
            assert refused.code == "invalid"
            assert "this node has no registry of people" in refused.detail
            assert _texts(alice, room) == []


def _session(accounts: dict, members: set[str] = frozenset(), links=None, fail=False):
    def state(agent: str):
        if fail:
            raise AccountsFileError("unreadable")
        return accounts.get(agent)

    seen: list = []
    store = SimpleNamespace(rooms_of_key=lambda key: {"a-room"} if key in members else set())
    server = SimpleNamespace(
        accounts=SimpleNamespace(state=state),
        accounts_unusable=seen.append,
        node=SimpleNamespace(name="thor", store=store),
        links=links,
        registry=None,
    )
    return SimpleNamespace(server=server, seen=seen)


def _agent(session, name: str) -> str | None:
    return mentions.problem_for(session)({"kind": "agent", "id": name})


def test_an_agent_of_a_linked_node_or_of_a_room_is_known() -> None:
    linked = _session({}, links=lambda: [{"name": "odin"}, {"name": "thor-east"}])
    assert _agent(linked, "odin-bob") is None  # cannot be looked up from here: accepted
    assert _agent(linked, "thor-east-bob") is None  # the longest node name the id starts with
    assert "holds no agent account" in _agent(linked, "thor-bob")
    assert "starts with neither" in _agent(linked, "freya-bob")
    member = mentions.pkey({"kind": "agent", "id": "freya-bob"})
    assert _agent(_session({}, members={member}), "freya-bob") is None


def test_an_accounts_file_that_cannot_be_read_refuses_no_mention() -> None:
    session = _session({}, fail=True)
    assert _agent(session, "thor-bob") is None
    assert len(session.seen) == 1  # and the node is told its accounts file is unusable


def test_a_closed_thread_is_not_closed_again() -> None:
    with person_node(None) as node:
        alice, room = room_with(node)
        with alice:
            root = alice.post(room, "a root")
            alice.close_thread(room, root)
            again = _refused(alice.close_thread, room, root)
            assert again.code == "thread_closed"
            assert again.detail == "the thread is already closed"
            closes = [e for e in alice.history(room) if e["type"] == "thread.close"]
            assert len(closes) == 1
