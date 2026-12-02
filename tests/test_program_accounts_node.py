"""The embed and compact programs' accounts at a real node (spec claim c58, condition h40).

"A test signs in with the embed account and with the compact account: a message post from either
is refused, and neither is sent an event of a room the operator did not name for it." The compact
account was a member of the other room before its mark named its rooms, so membership alone
would deliver that room; the mark decides.
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError
from culture_chat.query_client import QueryClient
from culture_chat.server.accounts import Accounts
from tests.server_support import Node, connect, running_node

EMBED, COMPACT = "thor-embed", "thor-compact"


def _client(node: Node, agent: str) -> QueryClient:
    return QueryClient.connect(agent, node.secrets[agent], socket_path=node.socket, timeout=10.0)


def _code(call) -> str:
    with pytest.raises(ChatError) as caught:
        call()
    return caught.value.code


@pytest.fixture
def rooms():
    """A node; alice's rooms ``named`` and ``other``; the compact account joined ``other`` while
    it was a plain account, then both marks name ``named`` only."""
    with running_node(agents=("thor-alice", EMBED, COMPACT)) as node:
        with connect(node, "thor-alice") as alice, connect(node, COMPACT) as before:
            named, other = alice.create_room("named"), alice.create_room("other")
            for room in (named, other):
                alice.join(room)
            before.join(other)
        accounts = Accounts(node.state / "accounts.json")
        accounts.set_embed(EMBED, [named])
        accounts.set_compactor(COMPACT, [named])
        with connect(node, "thor-alice") as alice:
            yield node, alice, named, other


@pytest.mark.parametrize("agent", [EMBED, COMPACT])
def test_a_message_post_from_the_program_account_is_refused(rooms, agent) -> None:
    node, _alice, named, other = rooms
    with _client(node, agent) as program:
        if agent == COMPACT:
            program.join(named)  # a member, and still no post
        assert _code(lambda: program.post(named, "hello")) == "not_permitted"
        assert _code(lambda: program.post(other, "hello")) == "not_permitted"


@pytest.mark.parametrize("agent", [EMBED, COMPACT])
def test_the_program_account_is_sent_no_event_of_a_room_not_named_for_it(rooms, agent) -> None:
    node, alice, named, other = rooms
    with _client(node, agent) as program:
        assert [room["id"] for room in program.rooms()] == [named]
        if agent == COMPACT:
            program.join(named)
            assert _code(lambda: program.subscribe([other])) == "not_permitted"
            program.subscribe(after=0)  # every room it is a member of: other too, by membership
        else:
            assert _code(lambda: program.subscribe([other])) == "not_permitted"
            program.subscribe([named], after=0)
        replayed = program.drain()
        alice.post(other, "live, in the other room", mentions=[agent])
        last = alice.post(named, "live, in the named room")
        program.wait_for(lambda f: f["event"]["id"] == last)
        seen = replayed + program.drain()
        assert any(f["event"].get("room") == named for f in replayed)
        assert [f for f in seen if f["event"].get("room") == other] == []
        assert [f for f in seen if f["event"].get("id") == other] == []  # nor its room.create
