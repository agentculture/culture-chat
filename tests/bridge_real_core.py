"""The real culture-agents core (control API 4.0) with its stub harness, for opt-in tests.

``CULTURE_CHAT_BRIDGE_CORE`` names a culture-agents checkout whose ``core/`` is
built (``npm ci && npm run build``). ``CULTURE_CHAT_BRIDGE_AGENTS_PYTHON`` names
a Python that has that checkout's runtime dependencies (``agentfront``,
``jsonschema``), used to run its ``agents`` CLI (``python -m culture_agents`` with
the checkout on ``PYTHONPATH``). Without either, the tests skip as NOT VERIFIED.
The core runs hermetic: its own socket, state, allow-list and config, no sandbox.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

from culture_chat.bridge import unixhttp

CORE_ENV = "CULTURE_CHAT_BRIDGE_CORE"
PYTHON_ENV = "CULTURE_CHAT_BRIDGE_AGENTS_PYTHON"
AGENT = "thor-worker"
HERMETIC = {"stub": True, "dockerBin": "/nonexistent/docker", "openshellBin": "/nonexistent/x"}


def checkout() -> Path:
    given = os.environ.get(CORE_ENV)
    if not given:
        pytest.skip(
            f"NOT VERIFIED: the real core is opt-in: set {CORE_ENV} to a culture-agents checkout"
        )
    root = Path(given)
    if not (root / "core" / "dist" / "src" / "daemon" / "main.js").is_file():
        pytest.skip(f"NOT VERIFIED: {root}/core is not built (npm ci && npm run build)")
    if shutil.which("node") is None:
        pytest.skip("NOT VERIFIED: node is not on PATH")
    return root


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)  # nosec B603 B607


class RealCore:
    def __init__(self, root: Path):
        self.checkout = root
        self.base = Path(tempfile.mkdtemp(prefix="cb-"))
        self.socket = self.base / "core.sock"
        self.config = self.base / "config" / "culture-agents"
        self.config.mkdir(parents=True)
        (self.config / "harness.json").write_text(json.dumps(HERMETIC))
        (self.base / "server.yaml").write_text("server:\n  name: thor\n")
        self.repo = self.base / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README").write_text("bridge test\n")
        _git(self.repo, "add", "README")
        _git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t.invalid", "commit", "-qm", "one")
        entry = {"agent_id": AGENT, "harness": "stub", "repo": str(self.repo)}
        (self.config / "allowlist.json").write_text(json.dumps({"version": 1, "entries": [entry]}))
        keep = {k: v for k, v in os.environ.items() if not k.startswith("CULTURE_")}
        self.env = dict(
            keep,
            CULTURE_AGENTS_SOCKET=str(self.socket),
            CULTURE_AGENTS_STATE_DIR=str(self.base / "state"),
            CULTURE_SERVER_YAML=str(self.base / "server.yaml"),
            XDG_CONFIG_HOME=str(self.base / "config"),
            XDG_STATE_HOME=str(self.base / "xdg-state"),
            HOME=str(self.base),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.tokens = self.base / "xdg-state" / "culture-agents" / "tokens"  # the agents CLI's
        self.err = self.base / "core.err"
        self.proc: subprocess.Popen | None = None

    def start(self) -> RealCore:
        main = self.checkout / "core" / "dist" / "src" / "daemon" / "main.js"
        with open(self.err, "ab") as err:
            self.proc = subprocess.Popen(  # nosec B603 B607
                ["node", str(main)], env=self.env, stdout=subprocess.DEVNULL, stderr=err
            )
        deadline = time.monotonic() + 20
        while "listening on" not in self.err.read_text(errors="replace"):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"the core did not start: {self.err.read_text()}")
            time.sleep(0.1)
        return self

    def close(self) -> None:
        try:  # stop the workers of runs still active (a worker outlives its core)
            _, _, raw = unixhttp.request(
                str(self.socket), "GET", "/v1/runs?limit=500", headers={"Agents-Api-Version": "4.0"}
            )
            for run in json.loads(raw)["runs"]:
                if not run["terminal"] and run.get("worker_pid"):
                    os.kill(run["worker_pid"], 15)
        except (OSError, ValueError, KeyError):
            pass
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.base, ignore_errors=True)

    def agents(self, *args: str) -> subprocess.CompletedProcess:
        """The culture-agents CLI of the checkout, run as the same user, against this core."""
        python = os.environ.get(PYTHON_ENV)
        if not python:
            pytest.skip(f"NOT VERIFIED: set {PYTHON_ENV} to run 'agents' (needs agentfront)")
        env = dict(self.env, PYTHONPATH=str(self.checkout))
        return subprocess.run(  # nosec B603
            [python, "-m", "culture_agents", *args],
            env=env,
            cwd=self.base,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def wait(self, what: str, probe: Any, timeout: float = 20.0) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = probe()
            if found:
                return found
            time.sleep(0.2)
        raise AssertionError(f"timed out waiting for {what}: {self.err.read_text()[-2000:]}")
