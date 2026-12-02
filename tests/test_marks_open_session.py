"""A mark set on, or cleared from, an account while its session is open (review finding).

A session's reach is decided once, at sign-in. An agent that signed in with no mark is an
unrestricted agent, so the node closes its session when the ``embed`` or ``compactor`` mark
appears on its account (and when either disappears), within the accounts watch interval;
until then the send rules read the marks live, so a compaction into a room the mark does not
name, and any event from an embed-marked account, are refused. A node in this process
(``tests/inprocess_support.py``) runs the real session, rules and delivery code.
"""

from __future__ import annotations

import time

import pytest

from culture_chat.client import ChatError, Client, NodeUnavailable
from culture_chat.server import access
from culture_chat.server.accounts import Accounts
from tests.inprocess_support import InProcess, in_process_node

ALICE, PROGRAM = "thor-alice", "thor-program"
AGENTS = (ALICE, PROGRAM)
CHANGED = "the account's embed or compactor mark changed; sign in again"


def _connect(node: InProcess, agent: str) -> Client:
    return Client.connect(agent, node.secrets[agent], socket_path=node.socket, timeout=10.0)


def _accounts(node: InProcess) -> Accounts:
    return Accounts(node.state / "accounts.json")


def _code(call) -> str:
    with pytest.raises(ChatError) as caught:
        call()
    return caught.value.code


def _rooms(alice: Client) -> tuple[str, str, str, str]:
    named, other = alice.create_room("named"), alice.create_room("other")
    alice.join(named)
    alice.join(other)
    return named, other, alice.post(other, "one"), alice.post(other, "two")


def _compaction(first: str, last: str) -> dict:
    return {"first": first, "last": last, "model": "stand-in", "text": "compressed"}


def _closed_with(program: Client, seconds: float = 3.0) -> str:
    """The detail of the error the node pushes when it closes the session."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            program.next_event(max(0.0, deadline - time.monotonic()))
        except ChatError as err:
            return err.detail
        except (TimeoutError, NodeUnavailable):
            break
    return "not closed"


def _refusal(call) -> tuple[str, str]:
    with pytest.raises(ChatError) as caught:
        call()
    return caught.value.code, caught.value.detail


def test_compactor_mark_set_on_an_open_session_refuses_an_unnamed_room() -> None:
    with in_process_node([], agents=AGENTS, webs=()) as node:
        with _connect(node, ALICE) as alice, _connect(node, PROGRAM) as program:
            named, other, first, last = _rooms(alice)
            program.join(other)
            _accounts(node).set_compactor(PROGRAM, [named])
            refused = _code(
                lambda: program.send("room.compaction", _compaction(first, last), room=other)
            )
            assert refused == "not_permitted"


def test_embed_mark_set_on_an_open_session_refuses_a_post() -> None:
    with in_process_node([], agents=AGENTS, webs=()) as node:
        with _connect(node, ALICE) as alice, _connect(node, PROGRAM) as program:
            named, _other, _first, _last = _rooms(alice)
            program.join(named)
            _accounts(node).set_embed(PROGRAM, [named])
            assert _code(lambda: program.post(named, "still writing")) == "not_permitted"


@pytest.fixture
def no_close(monkeypatch):
    """The second line alone: the node does not close the session over the mark, so what
    refuses is the rules' live read of the marks."""
    monkeypatch.setattr(access, "marks_changed", lambda _session: False)


def test_the_rules_read_the_compactor_rooms_live(no_close) -> None:
    with in_process_node([], agents=AGENTS, webs=()) as node:
        with _connect(node, ALICE) as alice, _connect(node, PROGRAM) as program:
            named, other, first, last = _rooms(alice)
            inside = (alice.post(named, "a"), alice.post(named, "b"))
            program.join(other)
            program.join(named)
            _accounts(node).set_compactor(PROGRAM, [named])
            refused = _refusal(
                lambda: program.send("room.compaction", _compaction(first, last), room=other)
            )
            assert refused == ("not_permitted", "this session may not use that room")
            assert program.send("room.compaction", _compaction(*inside), room=named)


def test_the_rules_read_the_embed_mark_live(no_close) -> None:
    with in_process_node([], agents=AGENTS, webs=()) as node:
        with _connect(node, ALICE) as alice, _connect(node, PROGRAM) as program:
            named, _other, _first, _last = _rooms(alice)
            program.join(named)
            _accounts(node).set_embed(PROGRAM, [named])
            sent = _refusal(lambda: program.post(named, "still writing"))
            assert sent == ("not_permitted", "an embed account sends no event")
            created = _refusal(lambda: program.create_room("new"))
            assert created == ("not_permitted", "an embed account sends no event")


@pytest.mark.parametrize("mark", ["embed", "compactor"])
def test_a_mark_set_on_an_open_session_closes_it(mark: str) -> None:
    with in_process_node([], agents=AGENTS, webs=(), watch=True) as node:
        with _connect(node, ALICE) as alice, _connect(node, PROGRAM) as program:
            named, other, _first, _last = _rooms(alice)
            program.join(other)
            program.subscribe(after=0)
            getattr(_accounts(node), f"set_{mark}")(PROGRAM, [named])
            assert _closed_with(program) == CHANGED


@pytest.mark.parametrize("mark", ["embed", "compactor"])
def test_a_mark_cleared_from_an_open_session_closes_it(mark: str) -> None:
    with in_process_node([], agents=AGENTS, webs=(), watch=True) as node:
        with _connect(node, ALICE) as alice:
            named, _other, _first, _last = _rooms(alice)
        setter = getattr(_accounts(node), f"set_{mark}")
        setter(PROGRAM, [named])
        with _connect(node, PROGRAM) as program:
            program.subscribe([named], after=0) if mark == "embed" else program.join(named)
            setter(PROGRAM, None)
            assert _closed_with(program) == CHANGED


def test_naming_other_rooms_keeps_the_session_open() -> None:
    with in_process_node([], agents=AGENTS, webs=(), watch=True) as node:
        with _connect(node, ALICE) as alice:
            named, other, _first, _last = _rooms(alice)
        _accounts(node).set_compactor(PROGRAM, [named])
        with _connect(node, PROGRAM) as program:
            program.join(named)
            program.subscribe(after=0)
            program.drain()
            _accounts(node).set_compactor(PROGRAM, [named, other])
            assert _closed_with(program, 1.5) == "not closed"
