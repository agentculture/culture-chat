"""Start a real node process on a temporary Unix socket and wait for its readiness line."""

from __future__ import annotations

import json
import os
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from culture_chat.server.accounts import Accounts

READY_TIMEOUT = 20.0


@dataclass
class Node:
    name: str
    socket: Path
    state: Path
    proc: subprocess.Popen
    ready: dict
    secrets: dict[str, str] = field(default_factory=dict)
    err: Path | None = None  # the node's stderr, kept in a file so a failure can show it

    def stderr_text(self) -> str:
        try:
            return self.err.read_text("utf-8", errors="replace") if self.err else ""
        except OSError:
            return ""

    def diagnostics(self) -> str:
        """The node's exit status (or that it is still running) and its stderr."""
        status = self.proc.poll()
        state = "still running" if status is None else f"exited with status {status}"
        return f"node {self.name} {state}; its stderr:\n{self.stderr_text() or '(nothing)'}"

    def env(self, agent: str) -> dict[str, str]:
        """The environment a CLI client of this node runs with, signed in as ``agent``."""
        env = dict(os.environ)
        env.update(
            CULTURE_CHAT_SOCKET=str(self.socket),
            CULTURE_CHAT_STATE_DIR=str(self.state),
            CULTURE_CHAT_AGENT=agent,
            CULTURE_CHAT_CREDENTIAL=self.secrets.get(agent, ""),
        )
        return env


def _read_line(proc: subprocess.Popen, timeout: float) -> str:
    """The first line on the process's stdout, waited for (no fixed sleep)."""
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    deadline = time.monotonic() + timeout
    buf = b""
    while b"\n" not in buf:
        left = deadline - time.monotonic()
        if left <= 0 or not sel.select(left):
            raise TimeoutError("the node printed no readiness line")
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk:
            raise RuntimeError(f"the node exited with status {proc.wait()}")
        buf += chunk
    return buf.split(b"\n", 1)[0].decode()


def start_node(
    name: str,
    socket: Path,
    state: Path,
    err: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.Popen:
    """The node process; its stderr goes to the file ``err``, else to a pipe the caller reads.

    ``env`` is added to this process's environment, from which the database address
    (``CULTURE_CHAT_PG_DSN``) is always removed first: a node has a database only when the
    test gives it one.
    """
    full = {k: v for k, v in os.environ.items() if k != "CULTURE_CHAT_PG_DSN"}
    full.update(env or {})
    if err is None:
        return _popen(name, socket, state, subprocess.PIPE, full)
    with open(err, "ab") as stderr:
        return _popen(name, socket, state, stderr, full)


def _popen(name: str, socket: Path, state: Path, stderr, env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "culture_chat",
            "server",
            "run",
            "--node",
            name,
            "--socket",
            str(socket),
            "--state-dir",
            str(state),
            "--json",
        ],
        stdout=subprocess.PIPE,
        stderr=stderr,
        env=env,
    )


def stop_node(proc: subprocess.Popen) -> int:
    if proc.poll() is None:
        proc.terminate()
        try:
            return proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            return proc.wait()
    return proc.returncode


@contextmanager
def short_dir() -> Iterator[Path]:
    """A short private directory, so a socket path stays under the 108-byte limit."""
    path = Path(tempfile.mkdtemp(prefix="cc-"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def running_node(
    name: str = "thor",
    agents: tuple[str, ...] = ("thor-alice", "thor-bob"),
    bridges: tuple[str, ...] = (),
    webs: tuple[str, ...] = (),
    env: dict[str, str] | None = None,
    compactors: tuple[str, ...] = (),
    owners: dict[str, str] | None = None,
) -> Iterator[Node]:
    """A node process with these accounts; ``bridges``, ``webs`` and ``compactors`` carry
    those marks, and ``owners`` makes an account the personal agent of a person (an email).

    ``env`` is added to the node's environment (``start_node``), for example its database.
    """
    with short_dir() as base:
        state, socket = base / "state", base / "run" / "node.sock"
        accounts = Accounts(state / "accounts.json")
        secrets = {agent: accounts.add(agent) for agent in agents}
        for agent in bridges:
            accounts.set_bridge(agent, True)
        for agent in webs:
            accounts.set_web(agent, True)
        with accounts.edit() as data:  # marked, naming no room yet: ``compact_rooms`` names them
            for agent in compactors:
                data["agents"][agent]["compactor"] = []
        for agent, email in (owners or {}).items():
            accounts.set_owner(agent, email)
        err = base / "node.err"
        proc = start_node(name, socket, state, err, env)
        try:
            try:
                ready = json.loads(_read_line(proc, READY_TIMEOUT))
            except Exception as exc:
                exc.add_note(Node(name, socket, state, proc, {}, err=err).diagnostics())
                raise
            node = Node(name, socket, state, proc, ready, secrets, err)
            try:
                yield node
            except Exception as exc:
                if proc.poll() is not None or "node closed" in str(exc) or "broke" in str(exc):
                    exc.add_note(node.diagnostics())
                raise
        finally:
            stop_node(proc)
            proc.stdout.close()


def compact_rooms(node: Node, agent: str, rooms: list[str]) -> None:
    """Name the rooms an account with the compactor mark may read, join and compact."""
    Accounts(node.state / "accounts.json").set_compactor(agent, rooms)


def connect(node: Node, agent: str):
    from culture_chat.client import Client

    return Client.connect(agent, node.secrets[agent], socket_path=node.socket, timeout=10.0)
