"""The ``compactor`` mark and a personal agent's owner on an agent account (t6, t15).

Both are local state in ``accounts.json``, set the way the ``bridge`` and ``web`` marks
are: only on an account added here, never on an imported one. Since t15 the compactor mark
names the rooms the compact program's account may read, join and compact (spec claim c58).
"""

from __future__ import annotations

import json
import os

import pytest

from culture_chat.server.accounts import UNUSABLE_OWNER, Accounts
from tests.service_support import cli

ROOM_A = "thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.2"
ROOM_B = "thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.7"


def test_the_compactor_mark_is_set_read_listed_and_cleared(tmp_path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-compact")
    accounts.add("thor-alice")
    assert not accounts.is_compactor("thor-compact")
    accounts.set_compactor("thor-compact", [ROOM_B, ROOM_A, ROOM_A])
    assert accounts.is_compactor("thor-compact")
    assert accounts.compactor_rooms("thor-compact") == {ROOM_A, ROOM_B}
    assert not accounts.is_compactor("thor-alice")
    assert accounts.compactor_rooms("thor-alice") is None
    listed = {a["agent"]: a for a in accounts.list()}
    assert listed["thor-compact"].get("compactor") == [ROOM_A, ROOM_B]
    accounts.set_compactor("thor-compact", None)
    assert not accounts.is_compactor("thor-compact")


@pytest.mark.parametrize("rooms", [[], ["general"], ["thor.x.2", ROOM_A]])
def test_the_compactor_mark_names_room_ids_only(tmp_path, rooms) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-compact")
    with pytest.raises(ValueError, match="room ids"):
        accounts.set_compactor("thor-compact", rooms)
    assert accounts.compactor_rooms("thor-compact") is None


@pytest.mark.parametrize("value", [True, "yes", [7], ["general"]])
def test_a_compactor_mark_of_an_earlier_build_or_a_hand_edit_marks_and_names_no_room(
    tmp_path, value
) -> None:
    path = tmp_path / "accounts.json"
    accounts = Accounts(path)
    accounts.add("thor-x")
    data = json.loads(path.read_text())
    data["agents"]["thor-x"]["compactor"] = value
    path.write_text(json.dumps(data))
    assert accounts.is_compactor("thor-x")  # it keeps the limits of the mark: fails closed
    assert accounts.compactor_rooms("thor-x") == frozenset()


def test_an_owner_is_set_lowercased_read_listed_and_cleared(tmp_path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-annbot")
    assert accounts.owner_of("thor-annbot") is None
    accounts.set_owner("thor-annbot", "Ann@Example.com")
    assert accounts.owner_of("thor-annbot") == "ann@example.com"
    assert {a["agent"]: a for a in accounts.list()}["thor-annbot"]["owner"] == "ann@example.com"
    accounts.set_owner("thor-annbot", None)
    assert accounts.owner_of("thor-annbot") is None
    with pytest.raises(ValueError, match="email"):
        accounts.set_owner("thor-annbot", "not an address")


def test_an_imported_account_carries_neither_and_a_hand_edit_fails_closed(tmp_path) -> None:
    path = tmp_path / "accounts.json"
    accounts = Accounts(path)
    accounts.add("thor-x")
    data = json.loads(path.read_text())
    data["agents"]["thor-x"]["owner"] = 7
    imported = dict(data["agents"]["thor-x"], compactor=[ROOM_A], owner="ann@example.com")
    data["agents"]["thor-imp"] = dict(imported, imported="irc")
    path.write_text(json.dumps(data))
    assert accounts.owner_of("thor-x") == UNUSABLE_OWNER  # an owner, but naming no one
    assert not accounts.is_compactor("thor-imp")
    assert accounts.owner_of("thor-imp") is None
    with pytest.raises(ValueError, match="imported"):
        accounts.set_compactor("thor-imp", [ROOM_A])
    with pytest.raises(ValueError, match="imported"):
        accounts.set_owner("thor-imp", "ann@example.com")


def test_the_cli_sets_the_compactor_mark_and_an_owner(tmp_path) -> None:
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(tmp_path))
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-compact")
    accounts.add("thor-annbot")
    done = cli("accounts", "compactor", "thor-compact", "--rooms", ROOM_A, "--json", env=env)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"agent": "thor-compact", "compactor": [ROOM_A]}
    assert cli("accounts", "compactor", "thor-compact", "--on", env=env).returncode != 0
    done = cli("accounts", "owner", "thor-annbot", "--person", "ann@example.com", "--json", env=env)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"agent": "thor-annbot", "owner": "ann@example.com"}
    listed = cli("accounts", "list", env=env).stdout
    assert f"thor-compact active compactor={ROOM_A}" in listed
    assert "thor-annbot active owner=ann@example.com" in listed
    done = cli("accounts", "owner", "thor-annbot", "--off", env=env)
    assert done.returncode == 0
    assert Accounts(tmp_path / "accounts.json").owner_of("thor-annbot") is None
    assert cli("accounts", "owner", "thor-annbot", "--person", "nope", env=env).returncode == 1
    for path in (("accounts", "compactor"), ("accounts", "owner")):
        assert cli("explain", *path, env=env).returncode == 0


@pytest.mark.parametrize("owner", ["Ann@Example.com", "not an address", 7, None, False, ""])
def test_an_owner_present_but_not_a_lowercase_email_is_unusable_not_absent(tmp_path, owner) -> None:
    path = tmp_path / "accounts.json"
    accounts = Accounts(path)
    accounts.add("thor-annbot")
    data = json.loads(path.read_text())
    data["agents"]["thor-annbot"]["owner"] = owner
    path.write_text(json.dumps(data))
    assert accounts.owner_of("thor-annbot") == UNUSABLE_OWNER
    assert Accounts.owner_entry({"owner": "ann@example.com"}) == "ann@example.com"
    assert Accounts.owner_entry({}) is None
