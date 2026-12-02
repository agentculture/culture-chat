"""``python -m culture_chat.db``: two programs at once, a newer schema, a missing address.

Real processes against a real Postgres; the race is made certain, not hoped for: the test
holds the migration lock, starts both programs, waits until Postgres shows both of them
waiting on that lock, and only then lets go.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import psycopg
import pytest

from culture_chat.db import DSN_ENV
from culture_chat.db import migrations as mig
from culture_chat.db.connect import open_pool

WAIT = 60.0  # an upper bound for a stuck run, never a timing the test relies on

_WAITING = (
    "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database"
    " WHERE l.locktype = 'advisory' AND NOT l.granted AND d.datname = current_database()"
)


def _program(dsn: str | None, *args: str) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != DSN_ENV}
    if dsn is not None:
        env[DSN_ENV] = dsn
    return subprocess.Popen(
        [sys.executable, "-m", "culture_chat.db", *args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _run(dsn: str | None, *args: str) -> subprocess.CompletedProcess:
    proc = _program(dsn, *args)
    out, err = proc.communicate(timeout=WAIT)
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def _wait_for_waiters(conn, count: int) -> None:
    deadline = time.monotonic() + WAIT
    while conn.execute(_WAITING).fetchone()[0] < count:
        if time.monotonic() > deadline:
            pytest.fail(f"{count} programs never waited on the migration lock")
        time.sleep(0.02)  # polling a condition Postgres reports, not guessing a timing


def test_two_programs_started_at_once_create_the_schema_once(fresh_db: str) -> None:
    with psycopg.connect(fresh_db, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (mig.LOCK_KEY,))
        procs = [_program(fresh_db, "migrate"), _program(fresh_db, "migrate")]
        try:
            _wait_for_waiters(holder, 2)
        finally:
            holder.execute("SELECT pg_advisory_unlock(%s)", (mig.LOCK_KEY,))
        outputs = [p.communicate(timeout=WAIT) for p in procs]
        results = [(p.returncode, out, err) for p, (out, err) in zip(procs, outputs)]
        rows = holder.execute(
            "SELECT version, count(*) FROM schema_version GROUP BY version ORDER BY version"
        ).fetchall()
    assert [code for code, _, _ in results] == [0, 0], results
    applied = [out for _, out, _ in results if out.startswith("applied ")]
    current = [out for _, out, _ in results if "already at" in out]
    assert len(applied) == 1
    assert len(current) == 1, results
    assert rows == [(v, 1) for v in range(mig.CURRENT_VERSION + 1)]


def test_a_schema_one_version_ahead_gives_a_message_and_a_non_zero_exit(fresh_db: str) -> None:
    assert _run(fresh_db, "migrate").returncode == 0
    with psycopg.connect(fresh_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO schema_version (version, name, applied_at) VALUES (%s, %s, now())",
            (mig.CURRENT_VERSION + 1, f"{mig.CURRENT_VERSION + 1:04d}_future"),
        )
    for verb in ("migrate", "check"):
        done = _run(fresh_db, verb)
        assert done.returncode == 2, done
        assert "newer" in done.stderr
        assert str(mig.CURRENT_VERSION + 1) in done.stderr
        assert "Traceback" not in done.stderr
        assert done.stdout == ""


def test_check_passes_on_a_current_schema_and_refuses_an_empty_one(fresh_db: str) -> None:
    done = _run(fresh_db, "check")
    assert done.returncode == 2
    assert "not been created" in done.stderr
    assert _run(fresh_db, "migrate").returncode == 0
    done = _run(fresh_db, "check")
    assert done.returncode == 0
    assert f"version {mig.CURRENT_VERSION}" in done.stdout


def test_the_program_names_the_variable_when_it_is_unset() -> None:
    done = _run(None, "check")
    assert done.returncode == 2
    assert DSN_ENV in done.stderr
    assert "Traceback" not in done.stderr


def test_the_program_reports_an_unreachable_database_without_a_traceback(fresh_db: str) -> None:
    unreachable = psycopg.conninfo.make_conninfo(fresh_db, port="1", connect_timeout="5")
    done = _run(unreachable, "check")
    assert done.returncode == 2
    assert "could not connect" in done.stderr
    assert "Traceback" not in done.stderr


def test_the_program_refuses_an_unknown_verb() -> None:
    done = _run(None, "drop-everything")
    assert done.returncode == 1
    assert "Traceback" not in done.stderr


def test_a_pool_hands_out_checked_connections(pg_dsn: str) -> None:
    with open_pool(pg_dsn, max_size=2) as pool:
        with pool.connection() as conn:
            assert conn.execute("SELECT 1").fetchone()[0] == 1
            assert mig.require_current(conn) == mig.CURRENT_VERSION


def test_a_connection_error_that_repeats_the_address_reaches_nobody_with_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A driver may repeat the address it was given; the error text must not carry it on."""
    from culture_chat.db import DatabaseError, connect

    secret = "-".join(("made", "up", "value"))  # a stand-in the test looks for
    dsn = f"postgresql://chat:{secret}@127.0.0.1:1/chat"

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise psycopg.OperationalError(f"connection to {dsn} failed\nfailed for {dsn}: refused")

    monkeypatch.setattr(connect.psycopg, "connect", refuse)
    with pytest.raises(DatabaseError) as caught:
        connect.connect(dsn)
    text = str(caught.value)
    assert secret not in text
    assert "postgresql://" not in text
    assert "could not connect" in text
