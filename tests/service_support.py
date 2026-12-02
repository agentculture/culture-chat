"""Helpers for the service tests: a fake systemctl, two locally built wheels, and node runs."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tests.server_support import READY_TIMEOUT, _read_line

REPO = Path(__file__).resolve().parent.parent
FAKE = """#!/bin/sh
echo "$@" >> "$FAKE_SYSTEMCTL_LOG"
case "$*" in
  *"$FAKE_SYSTEMCTL_FAIL"*) [ -n "$FAKE_SYSTEMCTL_FAIL" ] && exit 1 ;;
esac
exit 0
"""


def plant_systemctl(base: Path, monkeypatch) -> Path:
    """A fake ``systemctl`` that logs its arguments; returns the log path."""
    script = base / "fake-systemctl"
    script.write_text(FAKE, encoding="utf-8")
    script.chmod(0o755)
    log = base / "systemctl.log"
    monkeypatch.setenv("CULTURE_CHAT_SYSTEMCTL", str(script))
    monkeypatch.setenv("FAKE_SYSTEMCTL_LOG", str(log))
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "")
    return log


def calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


#: The files and directories a wheel of this checkout is built from.
BUILD_INPUTS = ("pyproject.toml", "README.md", "LICENSE", "culture_chat", "contract")


def build_wheel(base: Path, version: str, source: Path = REPO) -> Path:
    """Build a wheel of ``source`` (default: this checkout) as ``version``, offline."""
    src = base / f"src-{version}"
    src.mkdir()
    # Only what the wheel is built from (pyproject.toml: the package, the contract, the
    # readme). Copying the whole checkout raced with files other test workers create and
    # remove beside it while this runs (coverage data files), which failed a CI run.
    for name in BUILD_INPUTS:
        item = source / name
        if item.is_dir():
            shutil.copytree(item, src / name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(item, src / name)
    text = (src / "pyproject.toml").read_text(encoding="utf-8")
    current = next(line for line in text.splitlines() if line.startswith("version = "))
    (src / "pyproject.toml").write_text(
        text.replace(current, f'version = "{version}"', 1), encoding="utf-8"
    )
    (src / "culture_chat" / "__init__.py").write_text(
        f'__version__ = "{version}"\n', encoding="utf-8"
    )
    out = base / f"wheel-{version}"
    subprocess.run(
        ["uv", "build", "--wheel", "--offline", "-o", str(out), str(src)],
        check=True,
        capture_output=True,
    )
    return next(out.glob("*.whl"))


def lend_dependencies(root: Path) -> None:
    """Let every release venv under ``root`` see this environment's packages (offline tests).

    The wheels are installed with ``--no-deps`` because the test machine has no index;
    a ``.pth`` file appends this interpreter's site-packages after the release's own.
    """
    import sysconfig

    lend = sysconfig.get_paths()["purelib"]
    for site in root.glob("releases/*/venv/lib/python*/site-packages"):
        (site / "zz_lend.pth").write_text(lend + "\n", encoding="utf-8")


def run_node(binary: Path, node: str, socket: Path, state: Path) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.Popen(
        [
            str(binary),
            "server",
            "run",
            "--node",
            node,
            "--socket",
            str(socket),
            "--state-dir",
            str(state),
            "--json",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    json.loads(_read_line(proc, READY_TIMEOUT))
    return proc


def cli(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        capture_output=True,
        text=True,
        env=env,
    )


@contextmanager
def listening(path: Path) -> Iterator[None]:
    """A socket at ``path`` that accepts connections, as a started node's does.

    The kernel completes a connect into the listen queue, so nothing needs to read;
    the socket is closed and its file removed afterwards.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(str(path))
        sock.listen(16)
        yield
    finally:
        sock.close()
        path.unlink(missing_ok=True)
