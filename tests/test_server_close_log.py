"""The node logs one line to stderr, without a secret, whenever it closes a session itself.

Also the test helper's side of it: a failure that shows the node closing or exiting carries
the node's exit status and stderr as a note.
"""

from __future__ import annotations

import time

import pytest

from culture_chat.client import ChatError, Client, NodeUnavailable
from culture_chat.server.accounts import Accounts
from tests.server_support import connect, running_node

WRONG = "w" * 43


def _wait_for(node, text: str, timeout: float = 10.0) -> str:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = node.stderr_text()
        if text in found:
            return found
        time.sleep(0.05)
    raise AssertionError(f"no {text!r} in the node's stderr: {node.stderr_text()!r}")


def test_a_wrong_credential_is_logged_with_the_reason_and_no_secret():
    with running_node() as node:
        with pytest.raises(ChatError):
            Client.connect("thor-alice", WRONG, socket_path=node.socket, timeout=5.0)
        log = _wait_for(node, "unauthenticated")
        assert "thor-alice" in log
        assert WRONG not in log
        assert node.secrets["thor-alice"] not in log
        assert len([x for x in log.splitlines() if "closed by the node" in x]) == 1


def test_a_suspended_account_is_logged_when_the_node_ends_its_session():
    with running_node() as node:
        bob = connect(node, "thor-bob")
        try:
            Accounts(node.state / "accounts.json").set_state("thor-bob", "suspended")
            log = _wait_for(node, "suspended")
            assert "thor-bob" in log
            assert node.secrets["thor-bob"] not in log
        finally:
            bob.close()


def test_a_shutdown_is_logged_for_each_open_session():
    with running_node() as node:
        alice = connect(node, "thor-alice")
        try:
            node.proc.terminate()
            node.proc.wait(timeout=10)
            log = node.stderr_text()
            assert "thor-alice closed by the node: the node is shutting down" in log
        finally:
            alice.close()


def test_a_failure_that_shows_the_node_gone_carries_its_status_and_stderr():
    caught: BaseException | None = None
    try:
        with running_node() as node:
            alice = connect(node, "thor-alice")
            node.proc.kill()
            node.proc.wait(timeout=10)
            alice.create_room("late")
    except NodeUnavailable as exc:
        caught = exc
    assert caught is not None
    notes = "\n".join(getattr(caught, "__notes__", []))
    assert "exited with status" in notes
    assert "its stderr" in notes
