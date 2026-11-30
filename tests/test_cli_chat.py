"""The chat CLI verbs: registry, explain coverage, end to end against a node, no crypto import."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from culture_chat.cli import _build_parser, main
from culture_chat.cli._registry import GROUPS
from culture_chat.explain import known_paths
from tests.server_support import running_node, short_dir


def _paths(parser: argparse.ArgumentParser, prefix: tuple = ()) -> list[tuple[str, ...]]:
    found = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                found.append(prefix + (name,))
                found += _paths(sub, prefix + (name,))
    return found


def test_every_registered_verb_has_an_explain_entry() -> None:
    paths = _paths(_build_parser())
    assert ("server", "run") in paths
    assert ("rooms", "create") in paths
    missing = [p for p in paths if p not in known_paths()]
    assert missing == []


def test_every_group_is_one_module_named_in_the_registry() -> None:
    assert {"server", "accounts", "rooms", "messages", "presence"} <= set(GROUPS)
    top = {p[0] for p in _paths(_build_parser()) if len(p) == 1}
    assert top == set(GROUPS)


def _cli(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_accounts_add_prints_the_secret_once(tmp_path: Path) -> None:
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(tmp_path / "state"))
    added = _cli(env, "accounts", "add", "thor-zed", "--json")
    assert added.returncode == 0, added.stderr
    printed = json.loads(added.stdout)["secret"]
    assert len(printed) >= 16
    assert added.stderr == ""
    listed = _cli(env, "accounts", "list", "--json")
    assert json.loads(listed.stdout) == [{"agent": "thor-zed", "state": "active"}]
    assert printed not in listed.stdout
    again = _cli(env, "accounts", "add", "thor-zed")
    assert again.returncode == 1
    assert "hint:" in again.stderr


def test_client_verbs_end_to_end() -> None:
    with running_node() as node:
        alice, bob = node.env("thor-alice"), node.env("thor-bob")
        made = _cli(alice, "rooms", "create", "general", "--title", "General", "--json")
        assert made.returncode == 0, made.stderr
        room = json.loads(made.stdout)["room"]
        assert _cli(alice, "rooms", "join", room).returncode == 0
        assert _cli(bob, "rooms", "join", room, "--json").returncode == 0
        posted = _cli(alice, "messages", "post", room, "hi bob", "--mention", "thor-bob", "--json")
        assert posted.returncode == 0, posted.stderr
        message_id = json.loads(posted.stdout)["id"]
        reply = _cli(bob, "messages", "post", room, "hi", "--thread", message_id, "--json")
        assert reply.returncode == 0, reply.stderr

        watched = _cli(bob, "messages", "watch", "--mentions-only", "--count", "1", "--json")
        assert watched.returncode == 0, watched.stderr
        frame = json.loads(watched.stdout.splitlines()[0])
        assert frame["event"]["id"] == message_id

        history = _cli(bob, "rooms", "history", room, "--json")
        events = json.loads(history.stdout)
        assert [e["data"].get("text") for e in events if e["type"] == "message.post"] == [
            "hi bob",
            "hi",
        ]
        text = _cli(bob, "rooms", "history", room)
        assert "thor-alice: hi bob" in text.stdout

        presence = _cli(bob, "presence", "set", "away", "--status", "lunch", "--json")
        assert presence.returncode == 0, presence.stderr
        assert json.loads(presence.stdout)["id"].startswith("thor.")
        left = _cli(bob, "rooms", "leave", room, "--json")
        assert left.returncode == 0, left.stderr


def test_watch_times_out_with_exit_1_when_too_few_events_arrive() -> None:
    with running_node() as node:
        env = node.env("thor-alice")
        done = _cli(env, "messages", "watch", "--count", "1", "--timeout", "0.5")
        assert done.returncode == 1
        assert "hint:" in done.stderr


def test_a_client_verb_without_a_node_exits_2_with_a_hint() -> None:
    with short_dir() as base:
        env = dict(os.environ, CULTURE_CHAT_SOCKET=str(base / "none.sock"))
        env.update(CULTURE_CHAT_AGENT="thor-alice", CULTURE_CHAT_CREDENTIAL="x" * 32)
        done = _cli(env, "rooms", "create", "x")
        assert done.returncode == 2
        assert "hint:" in done.stderr
        assert done.stdout == ""


def test_a_client_verb_without_a_credential_is_a_user_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("CULTURE_CHAT_CREDENTIAL", raising=False)
    monkeypatch.setenv("CULTURE_CHAT_AGENT", "thor-alice")
    assert main(["rooms", "create", "x"]) == 1
    assert "hint:" in capsys.readouterr().err


def test_the_client_and_cli_do_not_import_cryptography() -> None:
    code = (
        "import sys\n"
        "import culture_chat.client, culture_chat.server.accounts\n"
        "from culture_chat.cli import main\n"
        "for args in (['learn'], ['explain', 'rooms', 'create'], ['server', 'overview']):\n"
        "    assert main(args) == 0\n"
        "assert 'cryptography' not in sys.modules, 'cryptography was imported'\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
