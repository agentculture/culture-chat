"""A plan is a list of described steps; a dry run prints them, ``--apply`` runs them."""

from __future__ import annotations

import os
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

#: Seconds the post-start check gives the node's socket to accept a connection.
SOCKET_CHECK_TIMEOUT = 5.0


class StepError(RuntimeError):
    pass


@dataclass
class Step:
    description: str
    action: Callable[[], None]


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    on_failure: Callable[[], None] | None = None

    def add(self, description: str, action: Callable[[], None]) -> None:
        self.steps.append(Step(description, action))

    def descriptions(self) -> list[str]:
        return [s.description for s in self.steps]

    def run(self) -> None:
        try:
            for step in self.steps:
                step.action()
        except Exception:
            if self.on_failure:
                self.on_failure()
            raise


def systemctl_command() -> str:
    return os.environ.get("CULTURE_CHAT_SYSTEMCTL") or "systemctl"


def systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(
        [systemctl_command(), "--user", *args], capture_output=True, text=True, check=False
    )
    if check and done.returncode != 0:
        raise StepError(f"systemctl --user {' '.join(args)} failed ({done.returncode})")
    return done


def write_unit(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.new")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def unit_step(path: Path, text: str) -> str:
    """How writing ``text`` to ``path`` is described: new, replaced, or the same again."""
    try:
        found = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"write {path}"
    except OSError:
        return f"replace {path} (it cannot be read)"
    return f"write {path} (unchanged)" if found == text else f"replace {path} (its content differs)"


def wait_active(names: list[str], settle: float) -> None:
    """After a start: wait ``settle`` seconds, then each unit must be ``is-active``.

    With ``Type=simple`` a start returns once the process is forked, before it has
    proved anything; a process that fails within ``settle`` seconds is caught here,
    one that fails later is not.
    """
    if settle > 0:
        time.sleep(settle)
    for name in names:
        done = systemctl("is-active", name, check=False)
        if done.returncode != 0:
            state = done.stdout.strip() or "unknown"
            raise StepError(f"{name} is not active {settle:g}s after start ({state})")


def socket_step(path: Path) -> str:
    return f"connect to {path}: the node's socket must accept a connection"


def socket_accepts(path: Path, settle: float, timeout: float = SOCKET_CHECK_TIMEOUT) -> None:
    """After :func:`wait_active`: the node's socket must accept a connection.

    A plain connect, bounded by ``timeout``, closed at once: no hello is sent, so
    this proves the node listens, not that any client (the bridge) has signed in.
    """
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except OSError as err:
        reason = err.strerror or str(err) or type(err).__name__
        raise StepError(
            f"the node's socket {path} does not accept a connection {settle:g}s after start"
            f" ({reason})"
        ) from None
    finally:
        sock.close()
