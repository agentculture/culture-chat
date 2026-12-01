"""The bridge's store: read-only verbs, atomic writes, the audit file's mode, one serving bridge."""

from __future__ import annotations

import os
import stat
import subprocess
import sys

import pytest

from culture_chat.bridge import store as store_mod
from culture_chat.bridge.store import BridgeStore, StoreLocked

RUN = "thor-worker.run.01JDQ5V7M2K8X9Y0Z1A2B3C4D5"


def _cli(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", "bridge", *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def test_status_creates_nothing_and_changes_no_mode(tmp_path):
    missing = tmp_path / "missing"
    assert _cli("status", "--state-dir", str(missing), "--json").returncode == 0
    assert not missing.exists()
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o750)
    os.chmod(shared, 0o750)
    assert _cli("status", "--state-dir", str(shared)).returncode == 0
    assert sorted(os.listdir(shared)) == []
    assert stat.S_IMODE(os.stat(shared).st_mode) == 0o750


def test_replies_never_changes_the_mode_of_an_existing_state_directory(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o750)
    os.chmod(shared, 0o750)
    assert _cli("replies", "off", "--state-dir", str(shared)).returncode == 0
    assert stat.S_IMODE(os.stat(shared).st_mode) == 0o750
    assert stat.S_IMODE(os.stat(shared / "settings.json").st_mode) == 0o600
    assert BridgeStore(shared, tmp_path / "t").pass_replies() is False


def test_reads_create_no_directory(tmp_path):
    s = BridgeStore(tmp_path / "state", tmp_path / "tokens")
    assert list(s.records()) == []
    assert s.record(RUN) is None
    assert s.token(RUN) is None
    assert s.pass_replies() is True
    assert s.counts() == {}
    assert s.audit_lines() == []
    assert s.chat_position() == 0
    assert sorted(os.listdir(tmp_path)) == []


def test_a_failed_write_leaves_no_temporary_file(tmp_path, monkeypatch):
    s = BridgeStore(tmp_path / "state", tmp_path / "tokens")
    s.set_pass_replies(True)

    def refuse(*_args, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr(store_mod.os, "replace", refuse)
    with pytest.raises(OSError):
        s.set_pass_replies(False)
    assert sorted(os.listdir(tmp_path / "state")) == ["settings.json"]


def test_the_audit_file_is_created_owner_only(tmp_path, monkeypatch):
    s = BridgeStore(tmp_path / "state", tmp_path / "tokens")
    old = os.umask(0)
    try:
        # Without the after-the-fact chmod the file must still be 0600 from its creation.
        monkeypatch.setattr(store_mod.os, "chmod", lambda *_a, **_k: None)
        s.audit("x", "y")
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(tmp_path / "state" / "audit.jsonl").st_mode) == 0o600


def test_a_second_serving_bridge_on_the_same_state_is_refused(tmp_path):
    s = BridgeStore(tmp_path / "state", tmp_path / "tokens")
    with s.lock():
        with pytest.raises(StoreLocked):
            with BridgeStore(tmp_path / "state", tmp_path / "tokens").lock():
                pass  # pragma: no cover
        env = dict(os.environ, CULTURE_CHAT_AGENT="thor-bridge", CULTURE_CHAT_CREDENTIAL="x")
        env["CULTURE_CHAT_SOCKET"] = str(tmp_path / "no-node.sock")
        out = _cli("run", "--state-dir", str(tmp_path / "state"), env=env)
        assert out.returncode == 2
        assert "another culture-chat bridge run" in out.stderr
    with s.lock():  # released when the first one ends
        pass


@pytest.mark.parametrize(
    "pattern, good",
    [
        (store_mod.RUN_ID, RUN),
        (store_mod.TOKEN, "A" * 43),
    ],
)
def test_ids_with_a_trailing_newline_are_refused(pattern, good):
    assert pattern.fullmatch(good)
    assert pattern.match(good + "\n") is None
    assert pattern.search(good + "\n") is None
