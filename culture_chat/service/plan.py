"""A plan is a list of described steps; a dry run prints them, ``--apply`` runs them."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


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
