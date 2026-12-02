"""``bridge run`` waits for its node at start, and only at start: real processes, fake core.

Every bridge process is ended before the rig's directories go, also when an assertion
fails (``bridge_process``, ``start_bridge`` and ``stop_bridge`` see to it).
"""

from __future__ import annotations

import json
import signal
import subprocess
import time

import pytest

from culture_chat.client import NODE_WAIT_MAX
from tests.bridge_support import (
    BRIDGE,
    bridge_env,
    bridge_process,
    end_process,
    rig,
    run_cmd,
    start_bridge,
    state_args,
    stderr_until,
    stop_bridge,
)
from tests.server_support import _read_line, start_node, stop_node

WAITING = "waiting for the node"


def _run(env: dict[str, str], *extra: str) -> subprocess.CompletedProcess:
    """``bridge run`` to its end; killed by ``subprocess.run`` if it outlives the timeout."""
    return subprocess.run(run_cmd(*extra), env=env, capture_output=True, text=True, timeout=120)


def test_a_bridge_started_before_its_node_comes_up_once_the_node_appears():
    with rig() as r:
        env = bridge_env(r)
        assert stop_node(r.node.proc) is not None  # the node goes away before the bridge starts
        node = None
        with bridge_process(env, "--json", "--poll", "0.1", *state_args(r)) as proc:
            try:
                seen = stderr_until(proc, WAITING)
                assert proc.poll() is None  # still alive, not restarted by anything
                node = start_node("thor", r.node.socket, r.node.state, r.base / "node2.err")
                _read_line(node, 20)
                ready = json.loads(_read_line(proc, 20))
                assert ready == {"bridge": "ready", "as": BRIDGE, "node": "thor"}
                code, err = stop_bridge(proc)  # the bridge first, so it does not see the node go
            finally:
                if node is not None:
                    stop_node(node)
                    node.stdout.close()
        assert code == 0
        assert (seen + err).count(WAITING) == 1


def test_with_no_node_at_all_the_bridge_exits_2_as_before_after_the_wait():
    with rig() as r:
        env = bridge_env(r)
        stop_node(r.node.proc)
        began = time.monotonic()
        done = _run(env, "--node-wait", "1", *state_args(r))
        assert done.returncode == 2
        assert time.monotonic() - began >= 1.0
        assert "no node answers on" in done.stderr
        assert "hint: start the node: culture-chat server run" in done.stderr
        assert done.stderr.count(WAITING) == 1
        assert done.stdout == ""


def test_a_stop_signal_during_the_wait_ends_the_bridge_with_exit_0_at_once():
    with rig() as r:
        env = bridge_env(r)
        stop_node(r.node.proc)
        with bridge_process(env, "--json", "--node-wait", "600", *state_args(r)) as proc:
            seen = stderr_until(proc, WAITING)
            proc.send_signal(signal.SIGTERM)
            code = proc.wait(timeout=60)  # far below the 600 s wait; about one retry interval
            out, err = proc.stdout.read().decode(), seen + proc.stderr.read().decode()
        assert code == 0
        assert out == ""  # no ready line
        assert "error" not in err
        assert not r.core.requests  # the core was never contacted


def test_a_node_that_refuses_the_bridge_fails_at_once_not_after_the_wait():
    with rig() as r:
        env = bridge_env(r, CULTURE_CHAT_CREDENTIAL="-".join(("made", "up", "value")) + "x" * 32)
        done = _run(env, "--node-wait", str(NODE_WAIT_MAX), *state_args(r))
        assert done.returncode == 1
        assert "the node refused (unauthenticated)" in done.stderr
        assert WAITING not in done.stderr  # never retried


def test_a_node_lost_later_still_ends_the_bridge_without_waiting():
    with rig() as r:
        env = bridge_env(r)
        proc = start_bridge(env, r)
        try:
            stop_node(r.node.proc)
            code = proc.wait(timeout=60)
            err = proc.stderr.read().decode()
        finally:
            end_process(proc)
        assert code == 2
        assert "chat node:" in err
        assert WAITING not in err


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "-1", "600.5", "soon"])
@pytest.mark.parametrize("json_mode", [False, True])
def test_a_node_wait_that_is_not_seconds_from_0_to_600_is_a_usage_error(value, json_mode):
    with rig() as r:
        env = bridge_env(r)
        extra = ["--json"] if json_mode else []
        done = _run(env, *extra, f"--node-wait={value}", *state_args(r))
        assert done.returncode == 1
        assert done.stdout == ""
        if json_mode:
            shown = json.loads(done.stderr)
            assert shown["code"] == 1
            assert "--node-wait" in shown["message"]
        else:
            assert "error: argument --node-wait" in done.stderr
            assert "hint:" in done.stderr
        assert not r.core.requests


def test_node_wait_help_states_the_default_and_the_limit():
    from culture_chat.cli import _build_parser

    parser = _build_parser()
    bridge = parser._subparsers._group_actions[0].choices["bridge"]
    run = bridge._subparsers._group_actions[0].choices["run"]
    text = run.format_help()
    assert "default 30" in text
    assert "0 to 600" in text
