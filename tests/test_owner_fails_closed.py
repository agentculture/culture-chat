"""A personal agent's owner that cannot be used never makes the account an unrestricted agent.

An ``owner`` that is present but not a lowercase email (a hand edit) means the account reaches
nothing and opens no session; an owner that cannot be read at sign-in (the accounts file
became unusable after the secret was checked) refuses the sign-in. Both used to read as "no
owner", an agent limited by nothing.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from culture_chat.client import ChatError
from culture_chat.server import access, signin
from culture_chat.server.accounts import UNUSABLE_OWNER, Accounts, AccountsFileError
from culture_chat.server.registry import Registry
from culture_chat.server.rules import PERSONAL
from tests.inprocess_support import in_process_node
from tests.person_support import ANN, agent, person_node, room_with

BOT = "thor-annbot"
AGENTS = ("thor-alice", "thor-web", BOT)
ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"


def _session(owner, registry=None) -> SimpleNamespace:
    server = SimpleNamespace(registry=registry or Registry(lambda: []), guests=None)
    return SimpleNamespace(
        guest=False, embed=False, compactor=False, person=None, owner=owner, server=server
    )


def test_an_unusable_owner_reaches_no_room_and_sends_into_none() -> None:
    registry = Registry(lambda: [])
    registry.expect(UNUSABLE_OWNER, ROOM)  # even a grant held under that very text
    session = _session(UNUSABLE_OWNER, registry)
    assert access.role(session) == PERSONAL  # never AGENT, which no grant limits
    reach = access.reach(session)
    assert reach is not None
    assert not reach.room_ok(ROOM)
    assert not reach.send_ok(ROOM)
    assert access.creator(session) is None


def _edit_owner(path, value) -> None:
    data = json.loads(path.read_text())
    data["agents"][BOT]["owner"] = value
    path.write_text(json.dumps(data))


def test_an_account_whose_owner_mark_is_unusable_opens_no_session(pg_dsn) -> None:
    with person_node(pg_dsn, agents=AGENTS, owners={BOT: ANN}) as node:
        _edit_owner(node.state / "accounts.json", ANN.upper())
        with pytest.raises(ChatError) as caught:
            agent(node, BOT)
        assert caught.value.code == "not_permitted"
        assert "owner" in caught.value.detail


def test_an_open_session_whose_owner_mark_turns_unusable_is_closed(pg_dsn) -> None:
    with person_node(pg_dsn, agents=AGENTS, owners={BOT: ANN}) as node:
        alice, _room = room_with(node, "watched")
        with alice, agent(node, BOT) as bot:
            bot.subscribe()
            _edit_owner(node.state / "accounts.json", "not an address")
            with pytest.raises(ChatError) as caught:
                bot.next_event(timeout=10)
            assert caught.value.code == "not_permitted"


class _Unreadable:
    """An accounts file that turned unusable after the secret was checked."""

    def owner_of(self, agent: str):
        raise AccountsFileError("the accounts file is not valid", (1, 2, 3))


def test_a_sign_in_whose_owner_cannot_be_read_is_refused() -> None:
    reported: list = []
    server = SimpleNamespace(accounts=_Unreadable(), accounts_unusable=reported.append)
    with pytest.raises(signin.Refused) as caught:
        signin._owner(SimpleNamespace(server=server), BOT)
    assert caught.value.code == "unauthenticated"
    assert len(reported) == 1


def test_a_node_refuses_the_sign_in_when_the_owner_read_fails(monkeypatch) -> None:
    """On a node in this process: ``verify`` passes, then the owner cannot be read."""

    def unreadable(self, agent):
        raise AccountsFileError("the accounts file is not valid", (1, 2, 3))

    with in_process_node([], agents=AGENTS[:2]) as node:
        monkeypatch.setattr(Accounts, "owner_of", unreadable)
        from culture_chat.client import Client

        with pytest.raises(ChatError) as caught:
            Client.connect(AGENTS[0], node.secrets[AGENTS[0]], socket_path=node.socket)
        assert caught.value.code == "unauthenticated"
