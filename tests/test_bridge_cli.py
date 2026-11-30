"""``culture-chat bridge`` as an operator and a service unit run it: real processes, fake core."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from tests.bridge_support import ALICE, BRIDGE, rig
from tests.server_support import _read_line


def _env(r, **extra: str) -> dict[str, str]:
    env = r.node.env(BRIDGE)
    env.update(
        CULTURE_AGENTS_SOCKET=str(r.core.path),
        CULTURE_CHAT_BRIDGE_TOKEN_DIR=str(r.base / "tokens"),
    )
    env.update(extra)
    return env


def _cli(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", "bridge", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _state(r) -> list[str]:
    return ["--state-dir", str(r.base / "bridge")]


def _start(env: dict[str, str], r) -> subprocess.Popen:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "culture_chat",
            "bridge",
            "run",
            "--json",
            "--poll",
            "0.1",
            *_state(r),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    ready = json.loads(_read_line(proc, 20))
    assert ready == {"bridge": "ready", "as": BRIDGE, "node": "thor"}
    return proc


def _stop(proc: subprocess.Popen) -> tuple[int, str]:
    proc.send_signal(signal.SIGTERM)
    code = proc.wait(timeout=10)
    err = proc.stderr.read().decode()
    proc.stdout.close()
    proc.stderr.close()
    return code, err


def _until(probe, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = probe()
        if found:
            return found
        time.sleep(0.1)
    raise AssertionError("timed out")


def test_submit_run_stop_and_start_again_through_the_cli():
    with rig() as r:
        env = _env(r)
        sent = _cli(
            env,
            "submit",
            *_state(r),
            "--for",
            ALICE,
            "--room",
            r.room,
            "--agent",
            "thor-worker",
            "--harness",
            "stub",
            "--repo",
            "/srv/repo",
            "--task",
            "ask: which colour?",
            "--json",
        )
        assert sent.returncode == 0, sent.stderr
        run_id = json.loads(sent.stdout)["run_id"]
        held = r.store.token(run_id)
        assert held
        assert held not in sent.stdout + sent.stderr  # never printed
        r.core.state(run_id, "running")
        r.core.ask(run_id, "Which colour?")

        proc = _start(env, r)
        try:
            question = _until(lambda: r.run_posts(run_id, "question"))[0]
        finally:
            code, _ = _stop(proc)
        assert code == 0

        proc = _start(env, r)  # stopped and started again while the question is open
        try:
            time.sleep(1.0)
            assert len(r.run_posts(run_id, "question")) == 1
            r.alice.post(r.room, "blue", thread=question["id"])
            _until(lambda: r.core.answers(run_id))
        finally:
            code, err = _stop(proc)
        assert code == 0
        assert held not in err
        assert r.core.answers(run_id)[0]["data"]["answer"] == "blue"


def test_status_and_the_off_switch_through_the_cli():
    with rig() as r:
        env = _env(r)
        off = _cli(env, "replies", "off", *_state(r), "--json")
        assert off.returncode == 0
        assert json.loads(off.stdout) == {"pass_replies": False}
        assert r.store.pass_replies() is False
        run_id = r.submit()
        status = _cli(env, "status", *_state(r), "--json")
        shown = json.loads(status.stdout)
        assert shown["pass_replies"] is False
        assert shown["not_passed"] == {}
        assert [run["run_id"] for run in shown["runs"]] == [run_id]
        text = _cli(env, "status", *_state(r))
        assert "replies passed on: off" in text.stdout
        assert _cli(env, "replies", "on", *_state(r)).stdout.strip() == "replies on"


def test_the_bridge_exits_2_without_a_core_and_submit_refuses_another_host():
    with rig() as r:
        env = _env(r, CULTURE_AGENTS_SOCKET=str(Path(r.base) / "none.sock"))
        done = _cli(env, "run", *_state(r))
        assert done.returncode == 2
        assert "hint:" in done.stderr
        assert done.stdout == ""
        env = _env(r)
        refused = _cli(
            env,
            "submit",
            *_state(r),
            "--for",
            ALICE,
            "--room",
            r.room,
            "--agent",
            "odin-x",
            "--harness",
            "stub",
            "--repo",
            "/srv/repo",
            "--task",
            "t",
        )
        assert refused.returncode == 1
        assert "own host" in refused.stderr
        assert not any(req[0] == "POST" for req in r.core.requests)
        tokens = r.base / "tokens"
        assert not tokens.exists() or os.listdir(tokens) == []
