"""A post marked as run output is accepted only from a bridge identity of this node.

The origin's check (``rules.py``); the flag lives in the account entry
(``docs/accounts.md``). Real node processes, real sockets.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

import pytest

from culture_chat.client import ChatError
from culture_chat.server.accounts import Accounts
from tests.server_support import connect, running_node

RUN = {"run_id": "thor-worker.run.01ARZ3NDEKTSV4RRFFQ69G5FAV", "kind": "result"}


def _post(client, room: str, text: str = "output"):
    return client.send("message.post", {"text": text, "run": RUN}, room=room)


def _stored(node, text: str) -> int:
    db = sqlite3.connect(f"file:{node.state / 'node.db'}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT raw FROM log WHERE type = 'message.post'").fetchall()
    finally:
        db.close()
    return sum(1 for (raw,) in rows if json.loads(raw)["data"]["text"] == text)


def _accounts(node) -> Accounts:
    return Accounts(node.state / "accounts.json")


def _cli(node, *args):
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(node.state))
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _room(node, agent: str = "thor-alice") -> str:
    with connect(node, agent) as owner:
        room = owner.create_room("work")
        owner.join(room)
    return room


def test_an_ordinary_member_cannot_post_run_output_and_nothing_is_stored_or_delivered() -> None:
    with running_node(
        agents=("thor-alice", "thor-bob", "thor-bridge"), bridges=("thor-bridge",)
    ) as node:
        room = _room(node)
        with connect(node, "thor-bob") as bob, connect(node, "thor-alice") as alice:
            bob.join(room)
            alice.subscribe(rooms=[room])
            alice.drain()
            with pytest.raises(ChatError) as caught:
                _post(bob, room, "forged result")
            assert caught.value.code == "not_permitted"
            assert "bridge" in caught.value.detail
            assert _stored(node, "forged result") == 0
            ping = bob.post(room, "an ordinary post still works")
            seen = alice.wait_for(lambda f: f["event"]["id"] == ping, timeout=10)
            assert seen["event"]["data"]["text"] == "an ordinary post still works"
            assert not [f for f in alice.drain() if "forged" in json.dumps(f)]


def test_the_flagged_bridge_account_can_post_run_output() -> None:
    with running_node(agents=("thor-alice", "thor-bridge"), bridges=("thor-bridge",)) as node:
        room = _room(node)
        with connect(node, "thor-bridge") as bridge:
            bridge.join(room)
            event = _post(bridge, room, "real result")
        assert event
        assert _stored(node, "real result") == 1


def test_the_flag_changes_with_the_file_and_not_with_a_restart() -> None:
    with running_node(agents=("thor-alice", "thor-bridge")) as node:
        room = _room(node)
        with connect(node, "thor-bridge") as bridge:  # one session, open throughout
            bridge.join(room)
            with pytest.raises(ChatError) as caught:
                _post(bridge, room, "before")
            assert caught.value.code == "not_permitted"
            done = _cli(node, "accounts", "bridge", "thor-bridge", "--on", "--json")
            assert done.returncode == 0, done.stderr
            assert _post(bridge, room, "while on")
            done = _cli(node, "accounts", "bridge", "thor-bridge", "--off")
            assert done.returncode == 0, done.stderr
            with pytest.raises(ChatError) as caught:
                _post(bridge, room, "after")
            assert caught.value.code == "not_permitted"
        assert _stored(node, "while on") == 1
        assert _stored(node, "before") == _stored(node, "after") == 0


def test_the_flag_is_off_by_default_and_listed() -> None:
    with running_node(agents=("thor-alice",)) as node:
        assert _accounts(node).is_bridge("thor-alice") is False
        assert _accounts(node).is_bridge("thor-nobody") is False
        _accounts(node).set_bridge("thor-alice", True)
        assert _accounts(node).is_bridge("thor-alice") is True
        listed = json.loads(_cli(node, "accounts", "list", "--json").stdout)
        assert listed == [{"agent": "thor-alice", "state": "active", "bridge": True}]
        assert (node.state / "accounts.json").stat().st_mode & 0o777 == 0o600


def test_an_unknown_account_cannot_be_flagged_and_the_verb_needs_on_or_off() -> None:
    with running_node(agents=("thor-alice",)) as node:
        assert _cli(node, "accounts", "bridge", "thor-nobody", "--on").returncode == 1
        assert _cli(node, "accounts", "bridge", "thor-alice").returncode != 0  # --on or --off


def test_an_imported_account_never_gains_the_flag(tmp_path) -> None:
    from tests.accounts_support import record, write_source

    with running_node(agents=()) as node:
        source = write_source(tmp_path / "thor.json", record("thor-bridge", "s" * 20))
        done = _cli(node, "accounts", "import", f"thor={source}", "--json")
        assert done.returncode == 0, done.stderr
        assert _accounts(node).is_bridge("thor-bridge") is False
        refused = _cli(node, "accounts", "bridge", "thor-bridge", "--on")
        assert refused.returncode == 1
        assert "imported" in refused.stderr
        assert _accounts(node).is_bridge("thor-bridge") is False
        # a flag planted by hand on an imported entry is not honoured, and an import clears it
        with _accounts(node).edit() as data:
            data["agents"]["thor-bridge"]["bridge"] = True
        assert _accounts(node).is_bridge("thor-bridge") is False
        source = write_source(tmp_path / "thor.json", record("thor-bridge", "t" * 20))
        assert _cli(node, "accounts", "import", f"thor={source}").returncode == 0
        entry = json.loads((node.state / "accounts.json").read_text())["agents"]["thor-bridge"]
        assert "bridge" not in entry


def test_a_local_flagged_account_keeps_its_flag_through_an_import(tmp_path) -> None:
    from tests.accounts_support import record, write_source

    with running_node(agents=("thor-bridge", "thor-alice"), bridges=("thor-bridge",)) as node:
        source = write_source(
            tmp_path / "thor.json", record("thor-bridge", "s" * 20), record("thor-alice", "a" * 20)
        )
        assert _cli(node, "accounts", "import", f"thor={source}").returncode == 0
        assert _accounts(node).is_bridge("thor-bridge") is True  # local_account_kept
        assert _accounts(node).is_bridge("thor-alice") is False


def test_planted_the_refusal_is_the_flag_and_only_the_flag() -> None:
    """Plant the flag on an ordinary member by hand: the same post is then accepted.

    So the refusal in the first test can fail: it is caused by the flag being absent.
    A flag that is not the boolean ``true`` does not count either.
    """
    with running_node(agents=("thor-alice", "thor-bob")) as node:
        room = _room(node)
        with connect(node, "thor-bob") as bob:
            bob.join(room)
            for planted in ("true", 1, "yes", None, False):
                with _accounts(node).edit() as data:
                    data["agents"]["thor-bob"]["bridge"] = planted
                with pytest.raises(ChatError) as caught:
                    _post(bob, room, "planted")
                assert caught.value.code == "not_permitted", planted
            with _accounts(node).edit() as data:
                data["agents"]["thor-bob"]["bridge"] = True
            assert _post(bob, room, "planted ok")
        assert _stored(node, "planted") == 0
        assert _stored(node, "planted ok") == 1
