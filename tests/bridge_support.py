"""A real chat node, a fake core speaking control API 4.0, and a bridge between them."""

from __future__ import annotations

import json
import os
import selectors
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from culture_chat.bridge.core import CoreClient
from culture_chat.bridge.service import Bridge
from culture_chat.bridge.store import BridgeStore
from culture_chat.bridge.submit import submit
from culture_chat.store import order_key
from tests.bridge_fake_core import FakeCore
from tests.server_support import Node, _read_line, connect, running_node

BRIDGE, ALICE, BOB = "thor-bridge", "thor-alice", "thor-bob"
AGENT = "thor-worker"


@dataclass
class Rig:
    node: Node
    core: FakeCore
    store: BridgeStore
    alice: Any
    room: str
    stack: ExitStack
    base: Path

    def bridge(self, store: BridgeStore | None = None) -> Bridge:
        """A started bridge with its own chat session; closed with the rig."""
        chat = self.stack.enter_context(connect(self.node, BRIDGE))
        bridge = Bridge(chat, CoreClient(self.core.path, timeout=5), store or self.store)
        bridge.start()
        return bridge

    def submit(self, task: str = "say hello", *, room: Any = "default", **kw: Any) -> str:
        run = submit(
            CoreClient(self.core.path, timeout=5),
            self.store,
            owner=kw.pop("owner", ALICE),
            agent_id=kw.pop("agent_id", AGENT),
            harness="stub",
            repo="/srv/repo",
            task=task,
            room=self.room if room == "default" else room,
            **kw,
        )
        return run["run"]["id"]

    def history(self, room: str | None = None) -> list[dict[str, Any]]:
        return self.alice.history(room or self.room)

    def run_posts(self, run_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        return [
            e
            for e in self.history()
            if e["type"] == "message.post"
            and e["data"].get("run", {}).get("run_id") == run_id
            and (kind is None or e["data"]["run"]["kind"] == kind)
        ]

    def node_events(self) -> list[dict[str, Any]]:
        """Every event in the node's log, read from its store file (read-only)."""
        return [json.loads(raw) for (raw,) in self._query("SELECT raw FROM log ORDER BY position")]

    def stored_presence(self) -> list[tuple]:
        return self._query("SELECT participant, state, status FROM presence")

    def _query(self, sql: str) -> list[tuple]:
        uri = f"file:{self.node.state / 'node.db'}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return list(conn.execute(sql))

    def thread(self, root: str) -> list[dict[str, Any]]:
        return sorted(
            [e for e in self.history() if e["data"].get("thread") == root or e["id"] == root],
            key=order_key,
        )


@contextmanager
def rig() -> Iterator[Rig]:
    with running_node(agents=(BRIDGE, ALICE, BOB), bridges=(BRIDGE,)) as node, ExitStack() as stack:
        base = node.socket.parent.parent
        core = FakeCore(base / "core.sock").start()
        stack.callback(core.stop)
        store = BridgeStore(base / "bridge", base / "tokens")
        alice = stack.enter_context(connect(node, ALICE))
        room = alice.create_room("work")
        alice.join(room)
        yield Rig(node, core, store, alice, room, stack, base)


def steps(bridge: Bridge, count: int = 3) -> None:
    for _ in range(count):
        bridge.step(wait=0.2)


# -- the bridge as a process, as an operator and a service unit run it ------------------


def bridge_env(r: Rig, **extra: str) -> dict[str, str]:
    """The environment ``bridge run`` gets: signed in as the bridge, the rig's core."""
    env = r.node.env(BRIDGE)
    env.update(
        CULTURE_AGENTS_SOCKET=str(r.core.path),
        CULTURE_CHAT_BRIDGE_TOKEN_DIR=str(r.base / "tokens"),
    )
    env.update(extra)
    return env


def state_args(r: Rig) -> list[str]:
    return ["--state-dir", str(r.base / "bridge")]


def run_cmd(*extra: str) -> list[str]:
    return [sys.executable, "-m", "culture_chat", "bridge", "run", *extra]


def spawn_bridge(env: dict[str, str], *extra: str) -> subprocess.Popen:
    return subprocess.Popen(
        run_cmd(*extra), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )


def end_process(proc: subprocess.Popen) -> None:
    """Kill ``proc`` if it still runs, reap it and close its pipes (a test's last word)."""
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()


@contextmanager
def bridge_process(env: dict[str, str], *extra: str) -> Iterator[subprocess.Popen]:
    """``bridge run`` as a child that is ended however the test ends."""
    proc = spawn_bridge(env, *extra)
    try:
        yield proc
    finally:
        end_process(proc)


def start_bridge(env: dict[str, str], r: Rig) -> subprocess.Popen:
    """A bridge that printed its ready line; killed again if it does not."""
    proc = spawn_bridge(env, "--json", "--poll", "0.1", *state_args(r))
    try:
        ready = json.loads(_read_line(proc, 20))
        assert ready == {"bridge": "ready", "as": BRIDGE, "node": "thor"}
    except BaseException:
        end_process(proc)
        raise
    return proc


def stop_bridge(proc: subprocess.Popen) -> tuple[int, str]:
    """SIGTERM, then the exit status and the rest of stderr; killed if it does not stop."""
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    try:
        code = proc.wait(timeout=10)
        err = proc.stderr.read().decode()
    finally:
        end_process(proc)
    return code, err


def stderr_until(proc: subprocess.Popen, text: str, timeout: float = 20.0) -> str:
    """The process's stderr up to and including the first line holding ``text``."""
    sel = selectors.DefaultSelector()
    sel.register(proc.stderr, selectors.EVENT_READ)
    deadline, buf = time.monotonic() + timeout, b""
    while text.encode() not in buf:
        left = deadline - time.monotonic()
        if left <= 0 or not sel.select(left):
            raise AssertionError(f"no {text!r} on stderr: {buf.decode()!r}")
        chunk = os.read(proc.stderr.fileno(), 4096)
        if not chunk:
            raise AssertionError(f"stderr closed: {buf.decode()!r}")
        buf += chunk
    return buf.decode()
