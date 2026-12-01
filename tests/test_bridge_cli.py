"""``culture-chat bridge`` as an operator and a service unit run it: real processes, fake core."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from tests.bridge_support import (
    ALICE,
    bridge_env,
    end_process,
    rig,
    start_bridge,
    state_args,
    stderr_until,
    stop_bridge,
)


def _cli(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", "bridge", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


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
        env = bridge_env(r)
        sent = _cli(
            env,
            "submit",
            *state_args(r),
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

        proc = start_bridge(env, r)
        try:
            question = _until(lambda: r.run_posts(run_id, "question"))[0]
        finally:
            code, _ = stop_bridge(proc)
        assert code == 0

        proc = start_bridge(env, r)  # stopped and started again while the question is open
        try:
            time.sleep(1.0)
            assert len(r.run_posts(run_id, "question")) == 1
            r.alice.post(r.room, "blue", thread=question["id"])
            _until(lambda: r.core.answers(run_id))
        finally:
            code, err = stop_bridge(proc)
        assert code == 0
        assert held not in err
        assert r.core.answers(run_id)[0]["data"]["answer"] == "blue"


def test_status_and_the_off_switch_through_the_cli():
    with rig() as r:
        env = bridge_env(r)
        off = _cli(env, "replies", "off", *state_args(r), "--json")
        assert off.returncode == 0
        assert json.loads(off.stdout) == {"pass_replies": False}
        assert r.store.pass_replies() is False
        run_id = r.submit()
        status = _cli(env, "status", *state_args(r), "--json")
        shown = json.loads(status.stdout)
        assert shown["pass_replies"] is False
        assert shown["not_passed"] == {}
        assert [run["run_id"] for run in shown["runs"]] == [run_id]
        text = _cli(env, "status", *state_args(r))
        assert "replies passed on: off" in text.stdout
        assert _cli(env, "replies", "on", *state_args(r)).stdout.strip() == "replies on"


def test_the_bridge_exits_2_without_a_core_and_submit_refuses_another_host():
    with rig() as r:
        env = bridge_env(r, CULTURE_AGENTS_SOCKET=str(Path(r.base) / "none.sock"))
        done = _cli(env, "run", *state_args(r))
        assert done.returncode == 2
        assert "hint:" in done.stderr
        assert done.stdout == ""
        env = bridge_env(r)
        refused = _cli(
            env,
            "submit",
            *state_args(r),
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


class _Stepper:
    """A bridge whose step raises what the node (or the core) pushed."""

    def __init__(self, err: Exception):
        self.err = err

    def step(self, wait: float) -> None:
        raise self.err


def test_a_too_large_close_from_the_node_asks_for_a_new_session():
    from culture_chat.cli._commands.bridge import serve_session
    from culture_chat.client import ChatError

    assert serve_session(_Stepper(ChatError("too_large", "4 MiB")), 0.1, {"now": False}) is True


def test_a_suspended_bridge_ends_with_an_environment_error():
    import pytest

    from culture_chat.cli._commands.bridge import serve_session
    from culture_chat.cli._errors import CliError
    from culture_chat.client import ChatError

    bridge, stop = _Stepper(ChatError("suspended", "by the operator")), {"now": False}
    with pytest.raises(CliError) as err:
        serve_session(bridge, 0.1, stop)
    assert err.value.code == 2


def test_an_incompatible_core_after_a_restart_ends_bridge_run_with_exit_2():
    from tests.bridge_fake_core import FakeCore

    with rig() as r:
        env = bridge_env(r)
        r.submit()
        proc, newer = start_bridge(env, r), None
        try:
            r.core.stop()  # the core goes away ...
            seen = stderr_until(proc, "retrying with backoff")  # the bridge saw it go
            newer = FakeCore(r.core.path, api="5.0").start()  # ... and a newer one answers
            code = proc.wait(timeout=30)
            err = seen + proc.stderr.read().decode()
        finally:
            end_process(proc)
            if newer is not None:
                newer.stop()
        assert code == 2
        assert err.count("5.0") == 1
