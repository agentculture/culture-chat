"""An unreadable accounts file closes no session, is logged once, and the watcher goes on.

What an unreadable or invalid ``accounts.json`` means for a running node (protocol v1,
"The client protocol"):
open sessions stay open, the per-frame check lets their frames through, a new sign-in
is refused, and enforcement resumes as soon as the file is valid again.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from culture_chat.client import ChatError, Client
from culture_chat.server.accounts import Accounts, AccountsFileError
from tests.server_support import connect, running_node

UNREADABLE = "cannot use the accounts file"


def _wait_for(node, text: str, count: int = 1, timeout: float = 10.0) -> str:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = node.stderr_text()
        if found.count(text) >= count:
            return found
        time.sleep(0.05)
    raise AssertionError(f"no {text!r} x{count} in the node's stderr: {node.stderr_text()!r}")


def test_a_corrupt_file_then_a_revocation_closes_the_idle_session_of_that_account() -> None:
    with running_node() as node:
        path = node.state / "accounts.json"
        good = json.loads(path.read_text())
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("watch")
            alice.join(room)
            bob.join(room)
            bob.subscribe()
            path.write_text("{not json", encoding="utf-8")
            _wait_for(node, UNREADABLE)
            # the per-frame check lets an open session through while the file is unreadable
            assert alice.post(room, "still here")
            alice.post(room, "and again")
            # a new sign-in cannot be checked, so it is refused
            with pytest.raises(ChatError) as refused:
                Client.connect(
                    "thor-alice", node.secrets["thor-alice"], socket_path=node.socket, timeout=5
                )
            assert refused.value.code == "unauthenticated"
            good["agents"]["thor-bob"]["state"] = "revoked"
            path.write_text(json.dumps(good), encoding="utf-8")
            with pytest.raises((ChatError, ConnectionError)):
                bob.wait_for(lambda f: False, timeout=10)  # the watcher closes bob's session
            assert alice.post(room, "alice is still active")
        log = node.stderr_text()
        assert log.count(UNREADABLE) == 1  # once for that one change, not per frame or poll
        assert "thor-bob" in log


def test_an_invalid_entry_is_reported_as_an_unreadable_file(tmp_path: Path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-alice")
    data = json.loads(accounts.path.read_text())
    data["agents"]["thor-alice"] = {"state": 5}
    accounts.path.write_text(json.dumps(data))
    with pytest.raises(AccountsFileError):
        accounts.state("thor-alice")


def test_a_file_that_is_not_utf8_is_reported_as_an_unreadable_file(tmp_path: Path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.path.write_bytes(b"\xff\xfe{")
    with pytest.raises(AccountsFileError):
        accounts.state("thor-alice")


def test_reads_are_served_from_memory_until_the_file_changes(tmp_path: Path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-alice")
    assert accounts.state("thor-alice") == "active"
    calls: list[int] = []
    original = accounts._read

    def counting():
        calls.append(1)
        return original()

    accounts._read = counting  # a test counts the parses of the file
    for _ in range(5):
        assert accounts.state("thor-alice") == "active"
    assert not calls
    accounts.set_state("thor-alice", "suspended")
    assert accounts.state("thor-alice") == "suspended"
