"""The bridge waits for its node at start, and only at start."""

from __future__ import annotations

import json
import subprocess
import sys
import time

import pytest

from culture_chat.client import NODE_RETRY, Client, NodeUnavailable
from tests.bridge_support import BRIDGE, rig
from tests.server_support import _read_line, start_node, stop_node
from tests.test_bridge_cli import _env, _start, _state, _stderr_until, _stop


class _Time:
    """A clock that only the injected sleep moves."""

    def __init__(self) -> None:
        self.now, self.sleeps = 0.0, []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _run_cmd(*extra: str) -> list[str]:
    return [sys.executable, "-m", "culture_chat", "bridge", "run", *extra]


def test_connect_retries_about_every_quarter_second_for_the_bounded_wait(tmp_path):
    fake, lines = _Time(), []
    with pytest.raises(NodeUnavailable) as err:
        Client.connect(
            "thor-bridge",
            "secret",
            socket_path=tmp_path / "none.sock",
            wait=2.0,
            log=lines.append,
            clock=fake.clock,
            sleep=fake.sleep,
        )
    assert "no node answers on" in str(err.value)
    assert fake.sleeps == [NODE_RETRY] * 8
    assert len(lines) == 1  # said once that it is waiting


def test_connect_without_a_wait_fails_at_once(tmp_path):
    fake = _Time()
    with pytest.raises(NodeUnavailable):
        Client.connect(
            "a", "b", socket_path=tmp_path / "none.sock", clock=fake.clock, sleep=fake.sleep
        )
    assert fake.sleeps == []


def test_a_bridge_started_before_its_node_comes_up_once_the_node_appears():
    with rig() as r:
        env = _env(r)
        assert stop_node(r.node.proc) is not None  # the node goes away before the bridge starts
        proc = subprocess.Popen(
            _run_cmd("--json", "--poll", "0.1", *_state(r)),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        node = None
        try:
            seen = _stderr_until(proc, "waiting for the node")
            assert proc.poll() is None  # still alive, not restarted by anything
            node = start_node("thor", r.node.socket, r.node.state, r.base / "node2.err")
            _read_line(node, 20)
            ready = json.loads(_read_line(proc, 20))
            assert ready == {"bridge": "ready", "as": BRIDGE, "node": "thor"}
        finally:
            code, err = _stop(proc)  # the bridge first, so it does not see the node go
            if node is not None:
                stop_node(node)
                node.stdout.close()
        assert code == 0
        assert (seen + err).count("waiting for the node") == 1


def test_with_no_node_at_all_the_bridge_exits_2_as_before_after_the_wait():
    with rig() as r:
        env = _env(r)
        stop_node(r.node.proc)
        began = time.monotonic()
        done = subprocess.run(
            _run_cmd("--node-wait", "1", *_state(r)),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert done.returncode == 2
        assert time.monotonic() - began >= 1.0
        assert "no node answers on" in done.stderr
        assert "hint: start the node: culture-chat server run" in done.stderr
        assert done.stdout == ""


def test_a_node_that_refuses_the_bridge_fails_at_once_not_after_the_wait():
    with rig() as r:
        env = _env(r, CULTURE_CHAT_CREDENTIAL="not-the-secret-" + "x" * 32)
        began = time.monotonic()
        done = subprocess.run(
            _run_cmd("--node-wait", "20", *_state(r)),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert done.returncode == 1
        assert "the node refused (unauthenticated)" in done.stderr
        assert time.monotonic() - began < 10.0


def test_a_node_lost_later_still_ends_the_bridge_without_waiting():
    with rig() as r:
        env = _env(r)
        proc = _start(env, r)
        stop_node(r.node.proc)
        began = time.monotonic()
        code = proc.wait(timeout=20)
        err = proc.stderr.read().decode()
        proc.stdout.close()
        proc.stderr.close()
        assert code == 2
        assert "chat node:" in err
        assert "waiting for the node" not in err
        assert time.monotonic() - began < 10.0
