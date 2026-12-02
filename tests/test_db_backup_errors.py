"""What a failed backup says (no host, address, port or user), its exit code, the docker path."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest

from culture_chat.cli._commands import database
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.db import backup

HOST, ADDR, USER = "db.example.invalid", "192.0.2.7", "chatrole"
PW = "-".join(("made", "up", "value"))
DSN = f"postgresql://{USER}:{PW}@{HOST}/chat"


def _tool(tmp_path: Path, stderr: str, name: str = "bad") -> Path:
    tool = tmp_path / name
    tool.write_text(f"#!/bin/sh\ncat >&2 <<'EOT'\n{stderr}\nEOT\nexit 1\n")
    tool.chmod(0o755)
    return tool


def _libpq(why: str) -> str:
    return f'pg_dump: error: connection to server at "{HOST}" ({ADDR}), port 5432 failed: {why}'


@pytest.mark.parametrize(
    "why, shown",
    [
        (f'FATAL:  password authentication failed for user "{USER}"', "refused the password"),
        ("Connection refused\n\tIs the server running on that host?", "no server answers"),
        (f'FATAL:  role "{USER}" does not exist', "role does not exist"),
        ('FATAL:  database "chat" does not exist', "database does not exist"),
        (f'FATAL:  no pg_hba.conf entry for host "{ADDR}", user "{USER}"', "no entry"),
        ("fe_sendauth: no password supplied", "none was supplied"),
    ],
)
def test_a_connection_failure_names_no_host_address_port_or_user(
    tmp_path: Path, why: str, shown: str
) -> None:
    tool = _tool(tmp_path, _libpq(why))
    with pytest.raises(backup.BackupError) as caught:
        backup.dump(DSN, tmp_path / "a.dump", pg_dump=str(tool))
    text = str(caught.value)
    assert shown in text
    for leak in (HOST, ADDR, USER, "5432", PW):
        assert leak not in text


def test_an_unrecognised_failure_gets_a_generic_message(tmp_path: Path) -> None:
    tool = _tool(tmp_path, f"something new about {HOST} and {USER}")
    with pytest.raises(backup.BackupError) as caught:
        backup.dump(DSN, tmp_path / "a.dump", pg_dump=str(tool))
    text = str(caught.value)
    assert "failed (exit 1)" in text
    for leak in (HOST, USER, "something new"):
        assert leak not in text


def _args(dest: Path) -> argparse.Namespace:
    return argparse.Namespace(to=str(dest), pg_dump=None, tool_dsn=None, json=True)


def test_the_exit_code_does_not_depend_on_the_word_path_in_the_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CULTURE_CHAT_PG_DSN", DSN)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _tool(bin_dir, "FATAL: password authentication failed", "pg_dump")
    monkeypatch.setenv("PATH", str(bin_dir))
    (tmp_path / "PATH").mkdir()
    failing = _args(tmp_path / "PATH" / "a.dump")
    with pytest.raises(CliError) as refused:  # the tool ran and failed: not an environment error
        database.cmd_backup(failing)
    assert refused.value.code == EXIT_USER_ERROR
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    absent = _args(tmp_path / "b.dump")
    with pytest.raises(CliError) as missing:
        database.cmd_backup(absent)
    assert missing.value.code == EXIT_ENV_ERROR


def test_a_destination_error_holding_the_word_path_is_a_user_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CULTURE_CHAT_PG_DSN", DSN)
    nowhere = _args(tmp_path / "PATH" / "a.dump")  # the folder does not exist
    with pytest.raises(CliError) as caught:
        database.cmd_backup(nowhere)
    assert "PATH" in str(caught.value)
    assert caught.value.code == EXIT_USER_ERROR


def _fake_docker(tmp_path: Path) -> Path:
    tool = tmp_path / "docker"
    tool.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$0.args"\nprintf "%s" "$PGPASSWORD" > "$0.env"\n'
    )
    tool.chmod(0o755)
    return tool


def test_a_docker_exec_tool_gets_the_password_by_name_only(tmp_path: Path) -> None:
    docker = _fake_docker(tmp_path)
    backup.dump(DSN, tmp_path / "a.dump", pg_dump=f"{docker} exec -i box pg_dump")
    args = (tmp_path / "docker.args").read_text().split("\n")
    assert args[:4] == ["exec", "-e", "PGPASSWORD", "-i"]
    assert PW not in args
    assert (tmp_path / "docker.env").read_text() == PW


def test_a_docker_exec_that_already_passes_the_variable_is_left_alone(tmp_path: Path) -> None:
    docker = _fake_docker(tmp_path)
    backup.dump(DSN, tmp_path / "a.dump", pg_dump=f"{docker} exec -e PGPASSWORD box pg_dump")
    args = (tmp_path / "docker.args").read_text().split("\n")
    assert args.count("PGPASSWORD") == 1


def test_a_plain_tool_is_not_given_docker_arguments(tmp_path: Path) -> None:
    tool = tmp_path / "spy"
    tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$0.args"\n')
    tool.chmod(0o755)
    backup.dump(DSN, tmp_path / "a.dump", pg_dump=str(tool))
    assert "PGPASSWORD" not in (tmp_path / "spy.args").read_text()
    assert os.path.exists(tmp_path / "a.dump")
