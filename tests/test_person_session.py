"""A person's session on the node: client protocol 2, the web mark, the registry's approval.

Against a real node process and the worker's real Postgres (``pg_dsn``). The person's
identity comes from a web-marked account that names the proof it checked; the node decides
from its copy of the registry (docs/protocol/client-v2.md).
"""

from __future__ import annotations

import json
import socket

import pytest

from culture_chat.client import ChatError, Client
from tests.person_support import (
    ANN,
    BEN,
    WEB,
    add_person,
    agent,
    grant,
    open_person,
    person_node,
    room_with,
)


def _raw_hello(node, frame: dict) -> dict:
    """Send one hello on a fresh connection; the node's first answer."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(str(node.socket))
        sock.sendall(json.dumps(frame).encode() + b"\n")
        return json.loads(sock.makefile("rb").readline())


def _hello(node, account: str, protocol: int, person: dict | None = None) -> dict:
    frame = {
        "frame": "hello",
        "protocol": protocol,
        "as": {"kind": "agent", "id": account},
        "credential": node.secrets[account],
    }
    if person is not None:
        frame["person"] = person
    return _raw_hello(node, frame)


def _refused(node, email: str, account: str = WEB) -> ChatError:
    with pytest.raises(ChatError) as caught:
        open_person(node, email, account=account)
    return caught.value


def test_a_person_named_by_an_account_without_the_web_mark_is_refused(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        err = _refused(node, ANN, account="thor-alice")
        assert err.code == "not_permitted"
        assert "web mark" in err.detail


def test_a_web_marked_account_opens_a_session_for_an_approved_person(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            assert ann.welcome["protocol"] == 2
            assert ann.welcome["participant"] == {"kind": "person", "email": ANN}


def test_a_persons_session_survives_its_first_and_later_frames(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node)
        grant(pg_conn, ANN, room)  # before the sign-in, whose fresh read sees it
        with alice, open_person(node, ANN) as ann:
            ann._write({"frame": "ping", "nonce": 7})  # the first frame after the welcome
            assert ann._until(lambda f: f.get("frame") == "pong")["nonce"] == 7
            ann.join(room)  # and frames after it; the person signs nothing, the node does
            ann.subscribe([room])
            post = alice.post(room, "hello ann")
            got = ann.wait_for(lambda f: f["event"]["id"] == post, timeout=10)
            assert got["event"]["data"]["text"] == "hello ann"
            mine = ann.post(room, "hello alice")
            sent = alice.history(room)
            assert any(
                e["id"] == mine and e["sender"] == {"kind": "person", "email": ANN} for e in sent
            )


@pytest.mark.parametrize("state", ["invited", "removed", "banned", "deleted"])
def test_a_person_the_registry_does_not_list_as_approved_is_refused(pg_conn, pg_dsn, state) -> None:
    add_person(pg_conn, ANN, state=state)
    with person_node(pg_dsn) as node:
        assert _refused(node, ANN).code == "suspended"


def test_a_person_the_registry_does_not_list_at_all_is_refused(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        assert _refused(node, BEN).code == "unauthenticated"


def test_an_email_not_in_lowercase_never_reaches_the_lookup(pg_conn, pg_dsn) -> None:
    """The hellos are written here, not by a client that lowercases first: the node itself
    refuses an email that is not lowercase (the contract's pattern), so no second spelling of
    a person is ever looked up; the client lowercases before it sends."""
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        upper = _hello(node, WEB, 2, {"email": ANN.upper(), "proof": "private_network"})
        assert upper["frame"] == "error"
        assert upper["code"] == "invalid"
        welcome = _hello(node, WEB, 2, {"email": ANN, "proof": "private_network"})
        assert welcome["participant"] == {"kind": "person", "email": ANN}
        with open_person(node, ANN.upper()) as ann:  # the client lowercases it
            assert ann.welcome["participant"]["email"] == ANN


def test_a_node_without_a_database_refuses_a_person_and_says_why() -> None:
    with person_node(None) as node:
        err = _refused(node, ANN)
        assert err.code == "unauthenticated"
        assert "no database" in err.detail
        with agent(node) as alice:  # agents work as before
            assert alice.create_room("still-agents")


def test_a_version_1_client_is_answered_as_before(pg_dsn) -> None:
    with person_node(pg_dsn) as node:
        welcome = _hello(node, "thor-alice", 1)
        assert welcome["frame"] == "welcome"
        assert set(welcome) == {"frame", "node", "epoch", "participant", "head"}
        with Client.connect("thor-alice", node.secrets["thor-alice"], socket_path=node.socket):
            pass


def test_a_version_2_agent_is_welcomed_with_protocol_2(pg_dsn) -> None:
    with person_node(pg_dsn) as node:
        welcome = _hello(node, "thor-alice", 2)
        assert welcome["frame"] == "welcome"
        assert welcome["protocol"] == 2
        assert welcome["participant"] == {"kind": "agent", "id": "thor-alice"}


def test_a_person_at_protocol_1_and_an_unknown_protocol_are_refused(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        person = {"email": ANN, "proof": "private_network"}
        assert _hello(node, WEB, 1, person)["code"] == "invalid"
        unknown = _hello(node, WEB, 3)
        assert unknown["code"] == "unsupported_version"
        assert "1 and 2" in unknown["detail"]


def test_a_proof_the_contract_does_not_name_is_refused(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        answer = _hello(node, WEB, 2, {"email": ANN, "proof": "said_so"})
        assert answer["frame"] == "error"
        assert answer["code"] == "invalid"


def test_the_web_mark_taken_away_closes_the_persons_session(pg_conn, pg_dsn) -> None:
    from culture_chat.server.accounts import Accounts

    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            Accounts(node.state / "accounts.json").set_web(WEB, False)
            with pytest.raises((ChatError, ConnectionError)) as caught:
                ann.next_event(timeout=10)
            if isinstance(caught.value, ChatError):
                assert caught.value.code == "not_permitted"


def test_a_person_never_posts_run_output_even_through_a_bridge_marked_account(
    pg_conn, pg_dsn
) -> None:
    from culture_chat.server.accounts import Accounts

    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        Accounts(node.state / "accounts.json").set_bridge(WEB, True)
        alice, room = room_with(node)
        grant(pg_conn, ANN, room)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            run = {"run_id": "thor-alice.run.01JDQ6X8Z5M3K7P9R2T4V6W8YA", "kind": "result"}
            with pytest.raises(ChatError) as caught:
                ann.send("message.post", {"text": "done", "run": run}, room=room)
            assert caught.value.code == "not_permitted"
