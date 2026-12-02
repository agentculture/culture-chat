"""The import learns the rooms' ids from the running node (``people import --as``).

The node answers the ``rooms`` query of an agent session at client protocol 2 (an agent with
no owner sees every room); the import never opens the node's store and never imports its code.
A grant by name that no room answers is not carried, and a later run carries it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import irclens_support as lens
from tests.server_support import connect, running_node


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    return lens.build(tmp_path / "irc-lens-copy.sqlite")


def _cli(dsn: str, *args: str):
    env = {**os.environ, "CULTURE_CHAT_PG_DSN": dsn}
    for name in ("CULTURE_CHAT_AGENT", "CULTURE_CHAT_CREDENTIAL", "CULTURE_CHAT_SOCKET"):
        env.pop(name, None)
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def _as(node, tmp_path: Path, agent: str = "thor-alice") -> list[str]:
    secret = tmp_path / "account.secret"
    secret.write_text(node.secrets[agent], encoding="utf-8")
    return ["--as", agent, "--credential-file", str(secret), "--socket", str(node.socket)]


def _grants(pg_conn) -> set[str]:
    return {r[0] for r in pg_conn.execute("SELECT room FROM grants")}


def test_the_import_carries_a_grant_as_the_room_id_the_node_gives(
    copy: Path, pg_conn, pg_dsn, tmp_path
) -> None:
    with running_node() as node, connect(node, "thor-alice") as alice:
        ops = alice.create_room("ops")  # #general is not a room yet
        who = _as(node, tmp_path)
        first = _cli(pg_dsn, "people", "import", "--from", str(copy), "--json", *who)
        assert first.returncode == 0, first.stderr
        report = json.loads(first.stdout)
        assert report["rooms"]["no_room"] == ["general"]  # named, so the operator can create it
        assert report["rooms"]["mapped"] == {"#Ops": ops}
        assert _grants(pg_conn) == {ops}
        assert "@" not in first.stdout
        general = alice.create_room("general")
        second = _cli(pg_dsn, "people", "import", "--from", str(copy), "--json", *who)
        assert json.loads(second.stdout)["rooms"]["no_room"] == []
        assert _grants(pg_conn) == {ops, general}  # ids, never names
        third = json.loads(
            _cli(pg_dsn, "people", "import", "--from", str(copy), "--json", *who).stdout
        )
        assert third["grants"]["added"] == 0
        assert third["people"]["added"] == 0


def test_the_text_report_names_the_missing_rooms_and_no_address(
    copy: Path, pg_conn, pg_dsn, tmp_path
) -> None:
    with running_node() as node:
        done = _cli(pg_dsn, "people", "import", "--from", str(copy), *_as(node, tmp_path))
        assert done.returncode == 0, done.stderr
        assert "ops" in done.stdout
        assert "general" in done.stdout
        assert "@" not in done.stdout


def test_a_room_map_file_alone_needs_no_node(copy: Path, pg_conn, pg_dsn, tmp_path) -> None:
    mapping = tmp_path / "rooms.json"
    mapping.write_text(
        json.dumps({c: f"thor.E1.{n}" for n, c in enumerate(lens.CHANNELS)}), encoding="utf-8"
    )
    done = _cli(pg_dsn, "people", "import", "--from", str(copy), "--room-map", str(mapping))
    assert done.returncode == 0, done.stderr
    assert _grants(pg_conn) == {"thor.E1.0", "thor.E1.1", "thor.E1.2", "thor.E1.3", "thor.E1.4"}


def test_without_a_node_or_a_map_for_every_room_the_import_says_what_to_pass(
    copy: Path, pg_conn, pg_dsn
) -> None:
    done = _cli(pg_dsn, "people", "import", "--from", str(copy))
    assert done.returncode == 1
    assert "--as" in done.stderr
    assert "Traceback" not in done.stderr
    assert _grants(pg_conn) == set()  # nothing was written
    count = pg_conn.execute("SELECT count(*) FROM people").fetchone()[0]
    assert count == 0


def test_a_node_that_is_not_there_is_an_error_and_writes_nothing(
    copy: Path, pg_conn, pg_dsn, tmp_path
) -> None:
    secret = tmp_path / "account.secret"
    secret.write_text("x", encoding="utf-8")
    done = _cli(
        pg_dsn, "people", "import", "--from", str(copy), "--as", "thor-alice",
        "--credential-file", str(secret), "--socket", str(tmp_path / "none.sock"),
    )  # fmt: skip
    assert done.returncode in (1, 2)
    assert "Traceback" not in done.stderr
    assert pg_conn.execute("SELECT count(*) FROM people").fetchone()[0] == 0
