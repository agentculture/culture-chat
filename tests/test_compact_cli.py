"""``culture-chat compact`` and ``culture-chat rooms compact`` as processes.

The program starts, takes up the operator's ask made with the CLI, compacts, stops on SIGTERM,
and says why it cannot start. The gateway is a stand-in on loopback; its counts are its own.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from culture_chat.compact import asks
from tests.compact_support import COMPACT, MODEL, compact_run, post_many
from tests.server_support import _read_line, short_dir
from tests.service_support import cli


def _env(node, key: str | None, agent: str = COMPACT) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CULTURE_CHAT_")}
    env.update(
        CULTURE_CHAT_SOCKET=str(node.socket),
        CULTURE_CHAT_STATE_DIR=str(node.state),
        CULTURE_CHAT_AGENT=agent,
        CULTURE_CHAT_CREDENTIAL=node.secrets.get(agent, ""),
    )
    if key is not None:
        env["CULTURE_CHAT_GATEWAY_KEY"] = key
    return env


def _program(*args: str, env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "culture_chat", "compact", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def _config(fake_url: str, **extra) -> str:
    return json.dumps({"gateway": fake_url, "model": MODEL, "interval_s": 1, **extra})


def test_the_operator_asks_with_the_cli_and_the_program_compacts_then_stops() -> None:
    with compact_run() as run, short_dir() as base:
        post_many(run, 3)
        env = _env(run.node, "k-" + os.urandom(8).hex())
        asked = cli("rooms", "compact", run.room, "--json", env=env)
        assert asked.returncode == 0, asked.stderr
        assert json.loads(asked.stdout) == {"room": run.room, "asked": True}
        again = cli("rooms", "compact", run.room, "--json", env=env)
        assert json.loads(again.stdout) == {"room": run.room, "asked": False}
        conf = base / "compact.json"
        conf.write_text(_config(run.fake.url, keep=1))
        proc = _program("--config", str(conf), "--json", env=env)
        try:
            ready = json.loads(_read_line(proc, 20.0))
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not run.compactions():
                time.sleep(0.1)
        finally:
            proc.send_signal(signal.SIGTERM)
            _out, err = proc.communicate(timeout=20)
    gateway = run.fake.url.removeprefix("http://")
    assert ready == {"compacting": True, "gateway": gateway, "model": MODEL}
    assert proc.returncode == 0
    assert run.fake.counts.chats == 1
    assert not asks.waiting(run.asks_dir, run.room)
    assert b"message number" not in err
    assert b"asked by operator" in err


def test_an_ask_for_something_that_is_not_a_room_id_is_refused() -> None:
    with short_dir() as base:
        env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(base))
        done = cli("rooms", "compact", "../general", "--json", env=env)
    assert done.returncode == 1
    assert json.loads(done.stderr)["code"] == 1


@pytest.mark.parametrize("missing, code", [("config", 1), ("model", 1), ("key", 2), ("agent", 2)])
def test_it_says_why_it_cannot_start(missing: str, code: int) -> None:
    with compact_run() as run, short_dir() as base:
        conf = base / "compact.json"
        if missing == "model":
            conf.write_text(json.dumps({"gateway": run.fake.url}))
        elif missing != "config":
            conf.write_text(_config(run.fake.url))
        key = None if missing == "key" else "k-" + os.urandom(8).hex()
        env = _env(run.node, key, agent="" if missing == "agent" else COMPACT)
        done = _program("--config", str(conf), "--json", env=env)
        _out, err = done.communicate(timeout=30)
    assert done.returncode == code
    assert json.loads(err)["code"] == code
    assert run.fake.counts.chats == 0
