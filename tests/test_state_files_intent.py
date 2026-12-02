"""A state file left behind does not keep ``doctor`` unhealthy forever (review finding).

A program that stopped cleanly and whose unit is not installed, or is installed and inactive
(stopped, not failed: what ``service status`` reads with ``is-active``), was stopped on purpose:
"not running (stopped on purpose)", not a failure. A unit that is installed and should run but
does not is a failure. ``service uninstall`` removes the state files of the units it removes, and
a node started without a database removes a ``registry-status.json`` left by a run with one.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from culture_chat.observe import files, report
from tests.server_support import READY_TIMEOUT, _read_line, short_dir, start_node, stop_node
from tests.service_support import calls, cli, plant_systemctl

STATE_OF = """#!/bin/sh
echo "$@" >> "$FAKE_SYSTEMCTL_LOG"
case "$*" in
  *is-active*) echo "$FAKE_UNIT_STATE"; [ "$FAKE_UNIT_STATE" = active ] || exit 3 ;;
esac
exit 0
"""


def _stopped(state: Path, name: str, **fields) -> None:
    reporter = files.Reporter(state, name)
    reporter.put(dict(fields), force=True)
    reporter.stop()


def _checks(found: dict) -> dict:
    return {c["id"]: c for c in report.checks(found)}


@pytest.mark.parametrize("unit", ["not installed", "inactive"])
@pytest.mark.parametrize("name", [files.EMBED_FILE, files.COMPACT_FILE])
def test_a_clean_stop_with_no_unit_running_is_on_purpose(tmp_path: Path, name, unit) -> None:
    _stopped(tmp_path, name, holding=False)
    kind = report.UNIT_OF_FILE[name]
    found = report.collect(tmp_path, units={kind: unit})
    check = _checks(found)[f"{kind}_running"]
    assert check["passed"] is True
    assert f"{kind}: not running (stopped on purpose" in check["message"]
    assert found[kind]["stopped_on_purpose"] is True


@pytest.mark.parametrize("unit", ["failed", "active", "activating", "unknown"])
def test_an_installed_unit_that_should_run_and_does_not_is_a_failure(tmp_path, unit) -> None:
    _stopped(tmp_path, files.EMBED_FILE, holding=False)
    found = report.collect(tmp_path, units={"embed": unit})
    check = _checks(found)["embed_running"]
    assert check["passed"] is False
    assert f"its unit is {unit}" in check["message"]


def test_a_program_that_did_not_stop_cleanly_is_a_failure_without_a_unit(tmp_path) -> None:
    files.write(tmp_path, files.EMBED_FILE, {"holding": False})
    doc = json.loads((tmp_path / files.EMBED_FILE).read_text())
    doc["pid"] = 2**22 + 12345  # no such process: it died without its last write
    (tmp_path / files.EMBED_FILE).write_text(json.dumps(doc))
    assert _checks(report.collect(tmp_path))["embed_running"]["passed"] is False


def test_a_node_stopped_on_purpose_leaves_postgres_unknown_not_failing(tmp_path) -> None:
    _stopped(tmp_path, files.NODE_FILE, failing=None, last_ok_at=1.0)
    quiet = _checks(report.collect(tmp_path, units={"server": "inactive"}))["postgres_answers"]
    assert quiet["passed"] is True
    assert "stopped on purpose" in quiet["message"]
    failed = _checks(report.collect(tmp_path, units={"server": "failed"}))["postgres_answers"]
    assert failed["passed"] is False


# -- doctor as a command, with the units systemd reports ------------------------------------


def _doctor(tmp_path: Path, monkeypatch, unit_state: str) -> subprocess.CompletedProcess:
    script = tmp_path / "fake-systemctl"
    script.write_text(STATE_OF, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("CULTURE_CHAT_SYSTEMCTL", str(script))
    monkeypatch.setenv("FAKE_SYSTEMCTL_LOG", str(tmp_path / "systemctl.log"))
    monkeypatch.setenv("FAKE_UNIT_STATE", unit_state)
    units = tmp_path / "units"
    units.mkdir(exist_ok=True)
    (units / "culture-chat-embed-thor.service").write_text("[Unit]\n")
    args = ["--state-dir", str(tmp_path / "st"), "--node", "thor", "--unit-dir", str(units)]
    return cli("doctor", *args, "--json")


def test_doctor_passes_a_program_whose_installed_unit_was_stopped(tmp_path, monkeypatch) -> None:
    (tmp_path / "st").mkdir()
    _stopped(tmp_path / "st", files.EMBED_FILE, holding=False)
    done = _doctor(tmp_path, monkeypatch, "inactive")
    checks = {c["id"]: c for c in json.loads(done.stdout)["checks"]}
    assert checks["embed_running"]["passed"] is True
    assert done.returncode == 0


def test_doctor_fails_a_program_whose_installed_unit_failed(tmp_path, monkeypatch) -> None:
    (tmp_path / "st").mkdir()
    _stopped(tmp_path / "st", files.EMBED_FILE, holding=False)
    done = _doctor(tmp_path, monkeypatch, "failed")
    checks = {c["id"]: c for c in json.loads(done.stdout)["checks"]}
    assert checks["embed_running"]["passed"] is False
    assert done.returncode == 2


# -- uninstall and a node without a database --------------------------------------------------


def _args(tmp_path: Path) -> list[str]:
    return [
        "--node", "thor", "--unit-dir", str(tmp_path / "units"), "--root", str(tmp_path / "root"),
        "--state-dir", str(tmp_path / "st"), "--socket", str(tmp_path / "s.sock"),
    ]  # fmt: skip


def test_uninstall_removes_the_state_files_of_the_units_it_removes(tmp_path, monkeypatch) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    state = tmp_path / "st"
    state.mkdir(mode=0o700)
    install = [*_args(tmp_path), "--without-bridge", "--with-embed"]
    assert cli("service", "install", *install, "--apply").returncode == 0
    for name in (files.NODE_FILE, files.EMBED_FILE, files.COMPACT_FILE):
        _stopped(state, name)
    dry = json.loads(cli("service", "uninstall", *_args(tmp_path), "--json").stdout)["steps"]
    assert f"remove {state / files.EMBED_FILE}" in dry
    assert (state / files.EMBED_FILE).exists()  # a dry run changes nothing
    log.unlink()
    assert cli("service", "uninstall", *_args(tmp_path), "--apply").returncode == 0
    assert not (state / files.NODE_FILE).exists()
    assert not (state / files.EMBED_FILE).exists()
    assert (state / files.COMPACT_FILE).exists()  # its unit was never installed: kept
    assert "--user daemon-reload" in calls(log)


def test_a_node_without_a_database_removes_an_earlier_registry_report() -> None:
    with short_dir() as base:
        state, socket = base / "state", base / "run" / "node.sock"
        state.mkdir(mode=0o700)
        files.write(state, files.NODE_FILE, {"failing": "old", "last_ok_at": 1.0})
        proc = start_node("thor", socket, state, base / "node.err")
        try:
            _read_line(proc, READY_TIMEOUT)
            assert not (state / files.NODE_FILE).exists()
            found = report.collect(state)
            assert found["postgres"] == {"configured": False}
        finally:
            stop_node(proc)
            proc.stdout.close()
