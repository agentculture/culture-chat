"""The embed account at a real node: it reads the rooms its mark names and sends nothing.

Culture-agents spec 2026-12-02 (overlooked-actors lens): the embed program signs in with an
account that carries its own mark and has a rule entry; it reads only the rooms the operator
names for it and can send nothing. A message post from it is refused, and it is sent no event of
a room the operator did not name for it, a mention included.
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError, NodeUnavailable
from culture_chat.query_client import QueryClient
from culture_chat.server.accounts import Accounts
from tests.server_support import Node, connect, running_node

EMBED = "thor-embed"


def _embed_client(node: Node) -> QueryClient:
    return QueryClient.connect(EMBED, node.secrets[EMBED], socket_path=node.socket, timeout=10.0)


@pytest.fixture
def named():
    """A node, alice's two rooms (the first named for the embed account) and the embed session."""
    with running_node(agents=("thor-alice", EMBED)) as node:
        with connect(node, "thor-alice") as alice:
            first, second = alice.create_room("named"), alice.create_room("other")
            alice.join(first)
            alice.join(second)
            Accounts(node.state / "accounts.json").set_embed(EMBED, [first])
            with _embed_client(node) as embed:
                yield node, alice, embed, first, second


def _code(call) -> str:
    with pytest.raises(ChatError) as caught:
        call()
    return caught.value.code


def test_the_embed_account_sends_nothing(named) -> None:
    _node, _alice, embed, first, _second = named
    assert _code(lambda: embed.post(first, "hello")) == "not_permitted"
    assert _code(lambda: embed.join(first)) == "not_permitted"
    assert _code(lambda: embed.create_room("mine")) == "not_permitted"
    assert _code(lambda: embed.set_presence("online")) == "not_permitted"


@pytest.mark.parametrize("kind", ["members", "threads", "presence", "peers"])
def test_the_embed_account_asks_no_query_but_rooms(named, kind) -> None:
    _node, _alice, embed, first, _second = named
    fields = {"room": first} if kind in ("members", "threads") else {}
    assert _code(lambda: embed._ask({"frame": kind, "request": "r1", **fields})) == "not_permitted"


def test_the_rooms_query_lists_only_the_named_rooms(named) -> None:
    _node, _alice, embed, first, _second = named
    assert [room["id"] for room in embed.rooms()] == [first]


def test_it_reads_a_named_room_without_joining_and_nothing_else(named) -> None:
    _node, alice, embed, first, second = named
    alice.post(second, "in the other room", mentions=[EMBED])
    alice.post(first, "in the named room")
    embed.subscribe([first], after=0)
    texts = [f["event"].get("data", {}).get("text") for f in embed.drain()]
    assert "in the named room" in texts
    assert "in the other room" not in texts
    alice.post(second, "live, other", mentions=[EMBED])
    alice.post(first, "live, named")
    seen = embed.wait_for(
        lambda f: f["event"].get("room") == first and f["event"]["type"] == "message.post"
    )
    assert seen["event"]["data"]["text"] == "live, named"
    assert all(f["event"].get("room") != second for f in embed.drain())


def test_a_room_not_named_or_no_room_at_all_cannot_be_subscribed(named) -> None:
    _node, _alice, embed, _first, second = named
    assert _code(lambda: embed.subscribe([second])) == "not_permitted"
    assert _code(lambda: embed.subscribe()) == "invalid"


def test_clearing_the_mark_stops_delivery_on_the_open_session(named) -> None:
    node, alice, embed, first, _second = named
    embed.subscribe([first], after=0)
    embed.drain()
    Accounts(node.state / "accounts.json").set_embed(EMBED, None)
    alice.post(first, "after the mark is gone")
    marker = alice.post(first, "barrier")
    with pytest.raises((TimeoutError, ChatError)):
        embed.wait_for(lambda f: f["event"]["id"] == marker, timeout=1.0)
    # The mark changed while the session was open: the node closed it (sign in again).
    with pytest.raises((ChatError, NodeUnavailable)):
        embed.post(first, "still nothing")
