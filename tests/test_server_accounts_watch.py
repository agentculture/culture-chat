"""The node's accounts watcher ends only the sessions of accounts that are no longer active."""

from __future__ import annotations

import json
import socket

import pytest

from culture_chat.client import ChatError
from culture_chat.server.accounts import Accounts
from tests.server_support import connect, running_node


def _hello(sock: socket.socket, agent: str, secret: str) -> dict:
    frame = {
        "frame": "hello",
        "protocol": 1,
        "as": {"kind": "agent", "id": agent},
        "credential": secret,
    }
    sock.sendall(json.dumps(frame).encode() + b"\n")
    return json.loads(sock.makefile("rb").readline())


def _subscribe_then_wait(client) -> None:
    client.subscribe([])
    client.next_event(timeout=10.0)


def test_a_change_of_the_accounts_file_ends_only_the_session_of_an_inactive_account() -> None:
    with running_node(agents=("thor-alice", "thor-bob", "thor-carol")) as node:
        accounts = Accounts(node.state / "accounts.json")
        waiting = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        waiting.settimeout(10)
        waiting.connect(str(node.socket))  # connected, no hello yet
        alice = connect(node, "thor-alice")
        bob = connect(node, "thor-bob")
        try:
            accounts.add("thor-dave")  # the file changes; nobody's state does
            accounts.set_state("thor-bob", "suspended")  # and bob's does
            with pytest.raises((ChatError, ConnectionError)):
                _subscribe_then_wait(bob)  # the watcher ran: bob's session ended
            # a signed-in active session survives the same change, and so does a client
            # that had connected and not yet signed in
            assert alice.create_room("still-here")
            welcome = _hello(waiting, "thor-carol", node.secrets["thor-carol"])
            assert welcome["frame"] == "welcome"
        finally:
            for client in (alice, bob):
                client.close()
            waiting.close()


def test_a_client_that_has_not_sent_hello_survives_the_watchers_pass_at_start() -> None:
    with running_node() as node:
        waiting = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        waiting.settimeout(10)
        try:
            waiting.connect(str(node.socket))
            Accounts(node.state / "accounts.json").add("thor-zed")
            waiting.settimeout(1.5)  # three watcher periods
            with pytest.raises(TimeoutError):
                waiting.recv(1)  # nothing is sent to it, and it is not closed
            waiting.settimeout(10)
            assert _hello(waiting, "thor-alice", node.secrets["thor-alice"])["frame"] == "welcome"
        finally:
            waiting.close()
