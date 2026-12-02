"""The ``embed`` mark on an agent account: the rooms the operator names for the embed program.

Local state in ``accounts.json``, set like the other marks: only on an account added here. The
mark's value is the list of room ids the account may read; a mark that is there but malformed
names no room (it fails closed: the account still sends nothing).
"""

from __future__ import annotations

import json
import os

import pytest

from culture_chat.server import rules
from culture_chat.server.accounts import Accounts
from tests.service_support import cli

ROOM_A = "thor.01KC0000000000000000000000.2"
ROOM_B = "thor.01KC0000000000000000000000.9"


def test_the_embed_mark_is_set_read_listed_and_cleared(tmp_path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-embed")
    accounts.add("thor-alice")
    assert accounts.embed_rooms("thor-embed") is None
    accounts.set_embed("thor-embed", [ROOM_B, ROOM_A, ROOM_A])
    assert accounts.embed_rooms("thor-embed") == {ROOM_A, ROOM_B}
    assert accounts.embed_rooms("thor-alice") is None
    listed = {a["agent"]: a for a in accounts.list()}
    assert listed["thor-embed"]["embed"] == [ROOM_A, ROOM_B]
    accounts.set_embed("thor-embed", None)
    assert accounts.embed_rooms("thor-embed") is None


@pytest.mark.parametrize("rooms", [[], ["general"], ["thor.x.1"], [7]])
def test_the_embed_mark_names_room_ids_only(tmp_path, rooms) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-embed")
    with pytest.raises(ValueError, match="room id"):
        accounts.set_embed("thor-embed", rooms)
    assert accounts.embed_rooms("thor-embed") is None


@pytest.mark.parametrize("value", ["yes", True, [ROOM_A, 7], {"rooms": [ROOM_A]}, None])
def test_a_hand_edited_mark_names_no_room_but_still_marks(tmp_path, value) -> None:
    path = tmp_path / "accounts.json"
    accounts = Accounts(path)
    accounts.add("thor-embed")
    data = json.loads(path.read_text())
    data["agents"]["thor-embed"]["embed"] = value
    data["agents"]["thor-imp"] = dict(data["agents"]["thor-embed"], embed=[ROOM_A], imported="irc")
    path.write_text(json.dumps(data))
    assert accounts.embed_rooms("thor-embed") == frozenset()
    assert accounts.embed_rooms("thor-imp") is None  # an imported account carries no mark
    with pytest.raises(ValueError, match="imported"):
        accounts.set_embed("thor-imp", [ROOM_A])


def test_the_cli_sets_and_clears_the_embed_mark(tmp_path) -> None:
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(tmp_path))
    Accounts(tmp_path / "accounts.json").add("thor-embed")
    done = cli(
        "accounts", "embed", "thor-embed", "--rooms", f"{ROOM_A},{ROOM_B}", "--json", env=env
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"agent": "thor-embed", "embed": [ROOM_A, ROOM_B]}
    assert f"thor-embed active embed={ROOM_A},{ROOM_B}" in cli("accounts", "list", env=env).stdout
    assert cli("accounts", "embed", "thor-embed", "--rooms", "general", env=env).returncode == 1
    done = cli("accounts", "embed", "thor-embed", "--off", "--json", env=env)
    assert json.loads(done.stdout) == {"agent": "thor-embed", "embed": None}
    assert Accounts(tmp_path / "accounts.json").embed_rooms("thor-embed") is None
    assert cli("explain", "accounts", "embed", env=env).returncode == 0


def test_the_rule_table_has_a_row_for_the_embed_mark() -> None:
    assert rules.EMBED_FRAMES == {"subscribe", "ping", "rooms"}
    assert rules.EMBED_FRAMES <= set(rules.CLIENT_FRAMES)
    refused = {f for f, r in rules.CLIENT_FRAMES.items() if r.after_hello} - rules.EMBED_FRAMES
    assert refused == {"send", "members", "threads", "presence", "peers"}
