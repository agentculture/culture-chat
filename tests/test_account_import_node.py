"""The import through the CLI, and a running node that obeys the accounts file."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from culture_chat.client import ChatError, Client
from tests.accounts_support import record, secret_of, three_sources, write_source
from tests.server_support import connect, running_node


def _cli(env, *args):
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _import(env, sources):
    args = [f"{node}={path}" for node, path in sources.items()]
    return _cli(env, "accounts", "import", *args, "--json")


def test_cli_import_signs_an_agent_in_on_a_running_node_then_a_revocation_locks_it_out(
    tmp_path,
) -> None:
    sources = three_sources(tmp_path)
    with running_node(agents=()) as node:
        env = node.env("thor-alice")
        done = _import(env, sources)
        assert done.returncode == 0, done.stderr
        report = json.loads(done.stdout)
        assert len(report["added"]) == 7
        assert len(report["conflicts"]) == 3
        secret = secret_of("thor-alice")
        with Client.connect("thor-alice", secret, socket_path=node.socket, timeout=10.0) as c:
            assert c.node
        # revoke in the source, import again: the next sign-in is refused
        write_source(
            sources["thor"],
            record("thor-alice", secret, "revoked"),
            record("thor-bob", secret_of("thor-bob"), "suspended"),
            record("thor-cy", secret_of("thor-cy")),
        )
        again = _import(env, sources)
        assert json.loads(again.stdout)["updated"] == [
            {"agent": "thor-alice", "changed": ["state"]}
        ]
        with pytest.raises(ChatError) as caught:
            Client.connect("thor-alice", secret, socket_path=node.socket, timeout=10.0)
        assert caught.value.code == "suspended"
        third = json.loads(_import(env, sources).stdout)
        assert third["added"] == []
        assert third["updated"] == []


def _subscribe_then_wait(client) -> None:
    client.subscribe([])
    client.next_event(timeout=10.0)


def test_a_state_change_closes_the_agents_open_session_without_another_frame(tmp_path) -> None:
    with running_node() as node:
        alice = connect(node, "thor-alice")
        try:
            env = node.env("thor-alice")
            done = _cli(env, "accounts", "revoke", "thor-alice", "--json")
            assert done.returncode == 0, done.stderr
            with pytest.raises((ChatError, ConnectionError)):
                _subscribe_then_wait(alice)
            bob_ok = connect(node, "thor-bob")
            bob_ok.close()
        finally:
            alice.close()


def test_cli_suspend_and_activate(tmp_path) -> None:
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(tmp_path / "state"))
    assert _cli(env, "accounts", "add", "thor-zed").returncode == 0
    assert _cli(env, "accounts", "suspend", "thor-zed").returncode == 0
    assert "suspended" in _cli(env, "accounts", "list").stdout
    assert _cli(env, "accounts", "activate", "thor-zed").returncode == 0
    assert "active" in _cli(env, "accounts", "list").stdout
    assert _cli(env, "accounts", "revoke", "thor-nobody").returncode == 1


def test_cli_import_of_a_bad_source_exits_1_and_writes_nothing(tmp_path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("nope")
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(tmp_path / "state"))
    done = _cli(env, "accounts", "import", f"thor={bad}")
    assert done.returncode == 1
    assert "hint:" in done.stderr
    assert not (tmp_path / "state" / "accounts.json").exists()
