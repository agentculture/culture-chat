"""No test reads the developer's real state directory (review finding).

``doctor`` reads the state directory and opens its ``node.db``; before this, a test of the
doctor read the real one of the machine it ran on. ``tests/conftest.py`` gives every test process
a temporary one, and this checks it holds here and in a child process.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from culture_chat import paths
from culture_chat.cli._commands import doctor
from tests.conftest import REAL_STATE_DIRS


def test_this_process_resolves_a_temporary_state_directory() -> None:
    assert paths.state_dir().absolute() not in REAL_STATE_DIRS


def test_a_child_process_resolves_a_temporary_state_directory() -> None:
    code = "from culture_chat.paths import state_dir; print(state_dir().absolute())"
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=30
    )
    assert Path(done.stdout.strip()) not in REAL_STATE_DIRS


def test_doctor_reads_the_tests_state_directory() -> None:
    found = doctor._diagnose()
    assert found["part_two"]["postgres"] == {"configured": False}


def test_resolving_the_real_state_directory_fails_the_test(monkeypatch) -> None:
    real = next(iter(REAL_STATE_DIRS))
    monkeypatch.setenv("CULTURE_CHAT_STATE_DIR", str(real))
    with pytest.raises(AssertionError, match="real state directory"):
        paths.state_dir()


def test_no_server_yaml_names_a_node() -> None:
    assert paths.read_node_name() is None
    assert "CULTURE_SERVER_YAML" in os.environ
