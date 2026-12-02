"""``service status`` and ``doctor`` show the part two state (task t16, spec c62, honesty h44).

Acceptance: with Postgres stopped and with the embed unit stopped, the status command and the
doctor each say so within 10 seconds, and the age shown grows. Postgres is stopped as the node
sees it (``PgProxy.stop``); the embed program is a real process that the test stops. Every run of
a verb is timed from outside, and the age is read twice.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict

from culture_chat.observe import compactions, files, report
from culture_chat.server.accounts import Accounts
from culture_chat.service import failures
from tests.compact_support import compact_run, post_many
from tests.db_roles_support import EMBED_ROLE, login_as
from tests.embed_support import stand_in
from tests.person_support import ANN, PgProxy, add_person, person_node, upstream_of
from tests.server_support import _read_line, running_node, short_dir

LIMIT = 10.0  # seconds, spec h44
EMBED = "thor-embed"


def _env(state: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CULTURE_CHAT_")}
    env["CULTURE_CHAT_STATE_DIR"] = str(state)
    return env


def _verb(state: Path, base: Path, *args: str) -> tuple[int, dict, float]:
    """Run a verb of the CLI as a process: its exit code, its JSON and how long it took."""
    start = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-m", "culture_chat", *args, "--json"],
        capture_output=True,
        env=_env(state),
        cwd=base,
        timeout=LIMIT * 3,
        check=False,
    )
    return done.returncode, json.loads(done.stdout), time.monotonic() - start


def _status(state: Path, base: Path) -> tuple[dict, float]:
    args = ["service", "status", "--node", "thor", "--state-dir", str(state)]
    args += ["--unit-dir", str(base / "units"), "--root", str(base / "rel"), "--allow-dev-root"]
    code, found, took = _verb(state, base, *args)
    assert code == 0
    return found["part_two"], took


def _doctor(state: Path, base: Path) -> tuple[int, dict, float]:
    code, found, took = _verb(state, base, "doctor")
    return code, {c["id"]: c for c in found["checks"]}, took


def _until(read, ok, seconds: float = LIMIT):
    """Read until ``ok(value)``; the value, or fail with the last one."""
    deadline = time.monotonic() + seconds
    while True:
        value = read()
        if ok(value) or time.monotonic() > deadline:
            return value
        time.sleep(0.2)


# -- the criterion: Postgres stopped ---------------------------------------------------


def test_with_postgres_stopped_status_and_doctor_say_so_within_10_seconds_and_the_age_grows(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    proxy = PgProxy(*upstream_of(pg_dsn))
    try:
        with person_node(proxy.dsn(pg_dsn)) as node, short_dir() as base:
            ok = _until(
                lambda: _status(node.state, base)[0]["postgres"], lambda p: p.get("answers")
            )
            assert ok["answers"] is True
            assert ok["copy_age_s"] < 5
            code, checks, _ = _doctor(node.state, base)
            assert checks["postgres_answers"]["passed"] is True
            stopped = time.monotonic()
            proxy.stop()
            first, took = _until_said(node.state, base, "postgres", lambda p: not p["answers"])
            said_after = time.monotonic() - stopped
            print(f"status said so {said_after:.1f} s after the stop; the call took {took:.2f} s")
            assert said_after < LIMIT
            assert took < LIMIT
            assert first["node_running"] is True
            # the node's own reason, a fixed one: no address, port or role in it
            assert failures.is_state_reason(first["why"])
            role = str(conninfo_to_dict(pg_dsn).get("user") or "")
            hidden = ("127.0.0.1", str(proxy.port), *upstream_of(pg_dsn)[:1], role)
            for word in (w for w in hidden if w):
                assert word not in first["why"], word
            time.sleep(1.5)
            second, _ = _status(node.state, base)
            assert second["postgres"]["answers"] is False
            assert second["postgres"]["copy_age_s"] > first["copy_age_s"]
            code, checks, took = _doctor(node.state, base)
            assert took < LIMIT
            assert code == 2
            assert checks["postgres_answers"]["passed"] is False
            assert "does not answer" in checks["postgres_answers"]["message"]
    finally:
        proxy.stop()


def _until_said(state: Path, base: Path, key: str, ok):
    last: dict = {}

    def read():
        nonlocal last
        part, took = _status(state, base)
        last = part[key]
        return last, took

    return _until(read, lambda pair: ok(pair[0]))


def test_with_the_node_stopped_the_age_of_its_copy_keeps_growing(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node, short_dir() as base:
        _until(lambda: _status(node.state, base)[0]["postgres"], lambda p: p.get("answers"))
        node.proc.send_signal(signal.SIGKILL)
        node.proc.wait(timeout=10)
        first, _ = _status(node.state, base)
        time.sleep(1.5)
        second, _ = _status(node.state, base)
    for seen in (first["postgres"], second["postgres"]):
        assert seen["node_running"] is False
        assert seen["answers"] is False
    assert second["postgres"]["copy_age_s"] > first["postgres"]["copy_age_s"]
    assert second["postgres"]["node_seen_s_ago"] > first["postgres"]["node_seen_s_ago"]


# -- the criterion: the embed unit stopped -----------------------------------------------


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGKILL])
def test_with_the_embed_unit_stopped_status_and_doctor_say_so_within_10_seconds_and_the_age_grows(
    how, pg_admin_dsn, pg_dsn, pg_conn
) -> None:
    with (
        running_node(agents=("thor-alice", EMBED)) as node,
        stand_in() as fake,
        login_as(pg_admin_dsn, pg_dsn, EMBED_ROLE) as dsn,
        short_dir() as base,
    ):
        from tests.server_support import connect

        with connect(node, "thor-alice") as alice:
            room = alice.create_room("named")
            alice.join(room)
            for n in range(3):
                alice.post(room, f"line {n}")
        Accounts(node.state / "accounts.json").set_embed(EMBED, [room])
        fake.admit = False  # the gateway says hold: the messages wait
        (base / "embed.json").write_text(json.dumps({"gateway": fake.url, "interval_s": 1}))
        env = _env(node.state)
        env.update(
            CULTURE_CHAT_SOCKET=str(node.socket),
            CULTURE_CHAT_AGENT=EMBED,
            CULTURE_CHAT_CREDENTIAL=node.secrets[EMBED],
            CULTURE_CHAT_PG_DSN=dsn,
            CULTURE_CHAT_GATEWAY_KEY="k-" + os.urandom(8).hex(),
        )
        proc = subprocess.Popen(
            [sys.executable, "-m", "culture_chat", "embed", "--config", str(base / "embed.json")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            _read_line(proc, 20.0)
            running = _until(
                lambda: _status(node.state, base)[0]["embed"],
                lambda e: e.get("waiting") == 3 and e["gateway_hold"],
            )
            assert running["running"] is True
            assert running["gateway_hold"] is True  # the stand-in said hold
            assert "hold" in running["hold_reason"]
            assert running["waiting"] == 3
            _, checks, _ = _doctor(node.state, base)
            assert checks["embed_running"]["passed"] is True
            stopped = time.monotonic()
            proc.send_signal(how)
            proc.wait(timeout=20)
            pair = _until_said(node.state, base, "embed", lambda e: not e["running"])
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=20)
        first, took = pair
        assert time.monotonic() - stopped < LIMIT
        assert took < LIMIT
        assert first["waiting"] == 3  # the last seen value, said to be old
        time.sleep(1.5)
        second, _ = _status(node.state, base)
        assert second["embed"]["running"] is False
        assert second["embed"]["seen_s_ago"] > first["seen_s_ago"]
        code, checks, took = _doctor(node.state, base)
        assert took < LIMIT
        assert "not running" in checks["embed_running"]["message"]
        assert "last seen" in checks["embed_running"]["message"]
        # A clean stop (SIGTERM) with no unit installed was on purpose and is not a failure;
        # a kill is (tests/test_state_files_intent.py covers an installed unit).
        assert code == (0 if how == signal.SIGTERM else 2)
        assert checks["embed_running"]["passed"] is (how == signal.SIGTERM)
        on_purpose = "stopped on purpose" in checks["embed_running"]["message"]
        assert on_purpose is (how == signal.SIGTERM)


# -- the other reported items ---------------------------------------------------------


def test_the_gateways_hold_and_the_last_compaction_of_a_room_are_shown() -> None:
    with compact_run() as run:
        post_many(run, 8)
        compactor = run.compactor(keep=2)
        compactor.reporter = files.Reporter(run.node.state, files.COMPACT_FILE)
        run.fake.admit = False
        assert compactor.step() == "hold"
        held = report.collect(run.node.state)
        assert held["compact"]["running"] is True
        assert held["compact"]["gateway_hold"] is True
        assert "hold" in held["compact"]["hold_reason"]
        assert held["compactions"]["rooms"] == []
        run.fake.admit = True
        assert compactor.step() == "done"
        found = report.collect(run.node.state)
        assert found["compact"]["gateway_hold"] is False
        (room,) = found["compactions"]["rooms"]
        assert room["room"] == run.room
        assert room["count"] == 1
        assert 0 <= room["last_s_ago"] < 30
        assert any("compaction: room" in line for line in report.lines(found))
        # no content, ids and ages only: the compaction's own text is nowhere in the report
        assert run.fake.chat_text not in json.dumps(found)
        assert run.fake.chat_text not in "\n".join(report.lines(found))


def test_a_file_whose_writer_is_silent_or_gone_is_not_running(tmp_path: Path) -> None:
    files.write(tmp_path, "x.json", {"waiting": 4})
    now = time.time()
    assert files.view(tmp_path, "x.json", now)["running"] is True
    late = files.view(tmp_path, "x.json", now + files.STALE_AFTER + 1)  # alive pid, silent
    assert late["running"] is False
    assert "no sign of life" in late["why_not"]
    assert late["fields"] == {"waiting": 4}  # the last seen value, never dropped
    assert files.view(tmp_path, "missing.json", now) == {"configured": False, "running": False}
    doc = json.loads((tmp_path / "x.json").read_text())
    doc["pid"] = 2**22 + 12345  # beyond the default pid range, so no such process
    (tmp_path / "x.json").write_text(json.dumps(doc))
    assert files.view(tmp_path, "x.json", now)["why_not"] == "its process is gone"


def test_a_state_file_is_private_and_a_reporter_marks_a_clean_stop(tmp_path: Path) -> None:
    reporter = files.Reporter(tmp_path, "y.json")
    reporter.put({"n": 1}, force=True)
    assert (tmp_path / "y.json").stat().st_mode & 0o777 == 0o600
    reporter.stop()
    seen = files.view(tmp_path, "y.json")
    assert seen["running"] is False
    assert seen["why_not"] == "stopped"
    assert not list(tmp_path.glob("*.tmp"))


def test_a_store_that_cannot_be_read_is_said_not_hidden(tmp_path: Path) -> None:
    (tmp_path / "node.db").write_text("not a database")
    found = compactions.last_per_room(tmp_path / "node.db")
    assert found["rooms"] == []
    assert "cannot be read" in found["error"]
    assert report.checks(report.collect(tmp_path))[-1]["passed"] is False
