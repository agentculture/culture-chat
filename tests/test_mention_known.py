"""A mention must name someone the post can be for; a closed thread is not closed twice.

Found by a live tester on a real node: a post that mentioned an agent or a person the node did
not hold was accepted, and the name went into the signed log; a second ``thread.close`` of one
thread was stored as a second event. Both are refused now, with the reason, where the event is
created. A person is refused by the grant for the room, whether the registry holds the address
or not, so the refusal does not tell who is in the registry.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from culture_chat.client import ChatError
from culture_chat.server import mentions
from culture_chat.server.accounts import AccountsFileError
from tests.person_support import ANN, BEN, add_person, grant, open_person, person_node, room_with

NO_GRANT = "no person of that address holds a grant for this room"
ROOM = "a-room"


def _refused(fn, *args, **kw) -> ChatError:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value


def _texts(client, room: str) -> list[str]:
    return [e["data"].get("text", "") for e in client.history(room) if e["type"] == "message.post"]


def _person(email: str) -> dict:
    return {"kind": "person", "email": email}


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
            assert "the node name odin, which is not this node (thor)" in elsewhere.detail
            # an account of this node is known, in the room or not
            alice.post(room, "bob?", mentions=["thor-bob"])
            assert _texts(alice, room) == ["bob?"]


def test_a_person_is_refused_by_the_grant_for_the_room_and_not_by_the_registry(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node)
        other = alice.create_room("other")
        alice.join(other)
        grant(pg_conn, ANN, room)
        with open_person(node, ANN):
            pass  # a sign-in waits for a read of the registry: the node's copy holds ann now
        with alice:
            alice.post(room, "ann?", mentions=[_person(ANN)])
            assert _texts(alice, room) == ["ann?"]
            in_registry = _refused(alice.post, other, "ann?", mentions=[_person(ANN)])
            not_in_it = _refused(alice.post, other, "ben?", mentions=[_person(BEN)])
            assert in_registry.code == not_in_it.code == "invalid"
            # the same words for a person the registry holds and one it does not
            assert in_registry.detail == f"the mention of {ANN}: {NO_GRANT}"
            assert not_in_it.detail == f"the mention of {BEN}: {NO_GRANT}"
            assert _texts(alice, other) == []


def test_a_node_with_no_database_holds_no_person_to_mention() -> None:
    with person_node(None) as node:
        alice, room = room_with(node)
        with alice:
            refused = _refused(alice.post, room, "ann?", mentions=[_person(ANN)])
            assert refused.code == "invalid"
            assert "this node has no registry of people" in refused.detail
            assert _texts(alice, room) == []


def _session(accounts=(), members=(), trusted=None, fail=False, registry=None):
    def state(agent: str):
        if fail:
            raise AccountsFileError("unreadable")
        return "active" if agent in accounts else None

    seen: list = []
    store = SimpleNamespace(is_member=lambda room, who: room == ROOM and who["id"] in members)
    server = SimpleNamespace(
        accounts=SimpleNamespace(state=state),
        accounts_unusable=seen.append,
        node=SimpleNamespace(name="thor", store=store),
        trusted=trusted,
        registry=registry,
    )
    return SimpleNamespace(server=server, seen=seen)


def _agent(session, name: str) -> str | None:
    return mentions.problem_for(session)({"kind": "agent", "id": name}, ROOM)


def test_an_agent_of_a_trusted_node_or_of_the_room_is_known() -> None:
    linked = _session(trusted=lambda: ["odin"])
    assert _agent(linked, "odin-bob") is None  # cannot be looked up from here: accepted
    assert "holds no agent account" in _agent(linked, "thor-bob")
    assert "the node name freya" in _agent(linked, "freya-bob")
    assert _agent(_session(members={"freya-bob"}), "freya-bob") is None
    assert _agent(_session(accounts={"thor-bob"}), "thor-bob") is None


def test_an_accounts_file_that_cannot_be_read_refuses_no_mention() -> None:
    session = _session(fail=True)
    assert _agent(session, "thor-bob") is None
    assert len(session.seen) == 1  # and the node is told its accounts file is unusable


@pytest.mark.parametrize(("last_ok", "expired"), [(None, False), (12.0, True)])
def test_a_registry_copy_that_cannot_say_refuses_no_person(last_ok, expired) -> None:
    """Never read (a node started while Postgres is away), or too old to use: what an agent
    posts does not wait on Postgres."""
    registry = SimpleNamespace(last_ok=last_ok, expired=expired, may_see=lambda email, room: False)
    session = _session(registry=registry)
    assert mentions.problem_for(session)(_person(ANN), ROOM) is None
    registry.last_ok, registry.expired = 12.0, False
    assert NO_GRANT in mentions.problem_for(session)(_person(ANN), ROOM)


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
