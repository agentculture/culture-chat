"""The ``web`` mark on an agent account: only such an account may open a session for a person."""

from __future__ import annotations

import json
import os

import pytest

from culture_chat.server.accounts import Accounts
from tests.service_support import cli


def test_the_web_mark_is_set_read_listed_and_cleared(tmp_path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    accounts.add("thor-web")
    accounts.add("thor-alice")
    assert not accounts.is_web("thor-web")
    accounts.set_web("thor-web", True)
    assert accounts.is_web("thor-web")
    assert not accounts.is_web("thor-alice")
    listed = {a["agent"]: a for a in accounts.list()}
    assert listed["thor-web"].get("web") is True
    assert "web" not in listed["thor-alice"]
    accounts.set_web("thor-web", False)
    assert not accounts.is_web("thor-web")


def test_only_the_boolean_true_counts_and_an_imported_account_cannot_carry_it(tmp_path) -> None:
    path = tmp_path / "accounts.json"
    accounts = Accounts(path)
    accounts.add("thor-web")
    data = json.loads(path.read_text())
    data["agents"]["thor-web"]["web"] = "yes"
    data["agents"]["thor-imp"] = dict(data["agents"]["thor-web"], web=True, imported="irc")
    path.write_text(json.dumps(data))
    assert not accounts.is_web("thor-web")
    assert not accounts.is_web("thor-imp")
    with pytest.raises(ValueError, match="imported"):
        accounts.set_web("thor-imp", True)
    with pytest.raises(ValueError, match="no account"):
        accounts.set_web("thor-nobody", True)


def test_the_cli_marks_an_account_for_the_web_program(tmp_path) -> None:
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(tmp_path))
    Accounts(tmp_path / "accounts.json").add("thor-web")
    done = cli("accounts", "web", "thor-web", "--on", "--json", env=env)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"agent": "thor-web", "web": True}
    assert Accounts(tmp_path / "accounts.json").is_web("thor-web")
    listed = cli("accounts", "list", env=env)
    assert "thor-web active web" in listed.stdout
    done = cli("accounts", "web", "thor-web", "--off", env=env)
    assert done.returncode == 0
    assert not Accounts(tmp_path / "accounts.json").is_web("thor-web")
    assert cli("accounts", "web", "thor-nobody", "--on", env=env).returncode == 1
    explained = cli("explain", "accounts", "web", env=env)
    assert explained.returncode == 0
    assert "person" in explained.stdout
