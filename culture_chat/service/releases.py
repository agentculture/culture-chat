"""Releases: one virtual environment per build under ``<root>/releases/<label>/venv``.

``<root>/current`` and ``<root>/previous`` are symlinks to a release's ``venv``. The units
run ``<root>/current/bin/culture-chat``, so an upgrade or a roll-back is one atomic symlink
swap; node state lives elsewhere (the state directory) and is never touched here.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", re.ASCII)
_FRAGILE = {".venv", "venv", ".worktrees"}


class ReleaseError(RuntimeError):
    pass


def default_root(env: dict[str, str] | None = None) -> Path:
    e = os.environ if env is None else env
    data = e.get("XDG_DATA_HOME", "")
    base = (
        Path(data) if data.startswith("/") else Path(e.get("HOME") or Path.home()) / ".local/share"
    )
    return base / "culture-chat"


def check_root(root: Path) -> None:
    """Refuse a root inside a project virtualenv or a worktree: removing it breaks the units."""
    bad = [p for p in root.parts if p in _FRAGILE or p.startswith(".worktrees")]
    if bad:
        raise ReleaseError(f"{root} is inside {bad[0]!r}, which a checkout cleanup can remove")


def label_from_wheel(wheel: Path) -> str:
    parts = wheel.name.split("-")
    if wheel.suffix != ".whl" or len(parts) < 5:
        raise ReleaseError(f"not a wheel file name: {wheel.name}")
    return parts[1]


def venv_dir(root: Path, label: str) -> Path:
    if not LABEL_RE.fullmatch(label):
        raise ReleaseError(f"not a release label: {label!r}")
    return root / "releases" / label / "venv"


def read_link(root: Path, name: str) -> str | None:
    link = root / name
    if not link.is_symlink():
        return None
    return Path(os.readlink(link)).parent.name


def labels(root: Path) -> list[str]:
    base = root / "releases"
    return sorted(p.name for p in base.iterdir() if (p / "venv").is_dir()) if base.is_dir() else []


def point(root: Path, name: str, label: str) -> None:
    """Atomically make ``<root>/<name>`` a symlink to the release's venv."""
    target = Path("releases") / label / "venv"
    if not (root / target).is_dir():
        raise ReleaseError(f"no release {label!r} under {root}")
    tmp = root / f".{name}.new"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(target)
    os.replace(tmp, root / name)


def _run(argv: list[str]) -> None:
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip().splitlines()[-3:]
        raise ReleaseError(f"{argv[0]} failed ({done.returncode}): {' '.join(tail)}")


def build(root: Path, wheel: Path, label: str, installer_args: list[str]) -> Path:
    """Create the release's venv and install ``wheel`` in it; an existing label is kept as is."""
    venv = venv_dir(root, label)
    if (venv / "bin" / "culture-chat").exists():
        return venv
    if not wheel.is_file():
        raise ReleaseError(f"no such wheel: {wheel}")
    if venv.exists():
        shutil.rmtree(venv)
    venv.parent.mkdir(parents=True, exist_ok=True)
    python = venv / "bin" / "python"
    try:
        if shutil.which("uv"):
            _run(["uv", "venv", "--quiet", "--python", sys.executable, str(venv)])
            _run(
                [
                    "uv",
                    "pip",
                    "install",
                    "--quiet",
                    "--python",
                    str(python),
                    *installer_args,
                    str(wheel),
                ]
            )
        else:
            _run([sys.executable, "-m", "venv", str(venv)])
            _run([str(python), "-m", "pip", "install", "--quiet", *installer_args, str(wheel)])
    except ReleaseError:
        shutil.rmtree(venv.parent, ignore_errors=True)
        raise
    return venv


def preflight(venv: Path) -> str:
    """Run the new build's ``--version``; returns its output."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(
        [str(venv / "bin" / "culture-chat"), "--version"],
        capture_output=True, text=True, check=False, env=env,
    )  # fmt: skip
    if done.returncode != 0:
        raise ReleaseError(f"the new build does not start: {done.stderr.strip()[-200:]}")
    return done.stdout.strip()
