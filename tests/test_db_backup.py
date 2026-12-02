"""Backup and restore of the chat's database: a real dump restored into an empty database."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import psycopg
import pytest

from culture_chat.db import backup
from culture_chat.db import irclens_source as isrc
from culture_chat.db import people_import as imp
from tests import irclens_support as lens
from tests.backup_support import tools

PW = "-".join(("made", "up", "value"))  # stands in for a password


def _fill(dsn: str, tmp_path: Path) -> dict:
    src = isrc.read_source(isrc.open_source(lens.build(tmp_path / "copy.sqlite")))
    with psycopg.connect(dsn) as conn:
        imp.run_import(conn, src)
        conn.commit()
        return imp.registry_counts(conn)


def test_a_dump_restored_into_an_empty_database_has_the_same_counts(
    pg_conn, pg_dsn, fresh_db, tmp_path
) -> None:
    work = tmp_path
    before = _fill(pg_dsn, work)
    tool = tools(pg_dsn)
    out = backup.dump(
        pg_dsn, work / "chat.dump", **{k: v for k, v in tool.items() if k != "pg_restore"}
    )
    mode = stat.S_IMODE(out.stat().st_mode)
    assert mode == 0o600
    assert out.stat().st_size > 0
    target_tool = tools(fresh_db)
    with psycopg.connect(fresh_db) as conn:
        counts = backup.restore(
            conn,
            fresh_db,
            out,
            pg_restore=target_tool["pg_restore"],
            tool_dsn=target_tool["tool_dsn"],
        )
        conn.commit()
        after = imp.registry_counts(conn)
        ledger = conn.execute("SELECT max(version) FROM schema_version").fetchone()[0]
    assert counts == {"people": before["people_total"], "grants": before["grants"], "consents": 3}
    assert after == before
    assert ledger >= 2


def test_a_restore_into_a_database_that_has_tables_is_refused(pg_conn, pg_dsn, tmp_path) -> None:
    dump_file = tmp_path / "x.dump"
    dump_file.write_bytes(b"PGDMP")
    with psycopg.connect(pg_dsn) as conn:
        with pytest.raises(backup.BackupError, match="empty database"):
            backup.restore(conn, pg_dsn, dump_file, pg_restore="false")


def test_the_dump_file_is_0600_even_under_a_permissive_umask(tmp_path: Path) -> None:
    tool = tmp_path / "fake-dump"
    tool.write_text("#!/bin/sh\necho DUMP\n", encoding="utf-8")
    tool.chmod(0o755)
    old = os.umask(0)
    try:
        out = backup.dump("postgresql:///x", tmp_path / "a.dump", pg_dump=str(tool))
    finally:
        os.umask(old)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert out.read_text() == "DUMP\n"


def test_a_path_inside_a_git_checkout_or_an_existing_file_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (repo / ".git").mkdir()
    with pytest.raises(backup.BackupError, match="git checkout"):
        backup.dump("postgresql:///x", repo / "sub" / "a.dump", pg_dump="true")
    assert not (repo / "sub" / "a.dump").exists()
    taken = tmp_path / "taken.dump"
    taken.write_text("keep", encoding="utf-8")
    with pytest.raises(backup.BackupError, match="never overwrites"):
        backup.dump("postgresql:///x", taken, pg_dump="true")
    assert taken.read_text() == "keep"
    with pytest.raises(backup.BackupError, match="does not exist"):
        backup.dump("postgresql:///x", tmp_path / "none" / "a.dump", pg_dump="true")


def test_a_failed_tool_leaves_no_partial_file_and_no_secret_in_the_message(tmp_path: Path) -> None:
    tool = tmp_path / "bad"
    tool.write_text("#!/bin/sh\necho partial\necho 'connection refused' >&2\nexit 1\n")
    tool.chmod(0o755)
    dsn = f"postgresql://chat:{PW}@db.example.com/chat"
    with pytest.raises(backup.BackupError) as caught:
        backup.dump(dsn, tmp_path / "a.dump", pg_dump=str(tool))
    assert "connection was refused" in str(caught.value)
    assert PW not in str(caught.value)
    assert not (tmp_path / "a.dump").exists()


def test_the_password_goes_to_the_tool_in_its_environment_not_its_arguments(tmp_path) -> None:
    tool = tmp_path / "spy"
    tool.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$0.args"\nprintf "%s" "$PGPASSWORD" > "$0.env"\n'
    )
    tool.chmod(0o755)
    dsn = f"postgresql://chat:{PW}@db.example.com/chat"
    backup.dump(dsn, tmp_path / "a.dump", pg_dump=str(tool))
    assert PW not in (tmp_path / "spy.args").read_text()
    assert (tmp_path / "spy.env").read_text() == PW


def test_a_missing_tool_says_how_to_run_it_in_the_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(backup.BackupError, match="docker exec -i <container> pg_dump"):
        backup.dump("postgresql:///x", tmp_path / "a.dump")
    assert backup.tool_missing() == ["pg_dump", "pg_restore"]
    assert not (tmp_path / "a.dump").exists()
