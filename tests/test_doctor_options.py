"""``doctor --state-dir`` and ``CULTURE_CHAT_STATE_DIR``, and the first line when both kinds of
check fail (review findings)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from culture_chat.cli._commands import doctor
from culture_chat.observe import files
from tests.service_support import cli


def _dead_embed(state: Path) -> None:
    state.mkdir(parents=True, exist_ok=True)
    files.write(state, files.EMBED_FILE, {"holding": False})
    doc = json.loads((state / files.EMBED_FILE).read_text())
    doc["pid"] = 2**22 + 12345  # no such process
    (state / files.EMBED_FILE).write_text(json.dumps(doc))


def _embed_check(done) -> dict:
    return {c["id"]: c for c in json.loads(done.stdout)["checks"]}["embed_running"]


def test_doctor_reads_the_state_directory_it_is_given(tmp_path: Path) -> None:
    _dead_embed(tmp_path / "other")
    done = cli("doctor", "--state-dir", str(tmp_path / "other"), "--json")
    assert _embed_check(done)["passed"] is False
    assert done.returncode == 2


def test_doctor_honours_culture_chat_state_dir(tmp_path: Path, monkeypatch) -> None:
    _dead_embed(tmp_path / "env")
    monkeypatch.setenv("CULTURE_CHAT_STATE_DIR", str(tmp_path / "env"))
    done = cli("doctor", "--json")
    assert _embed_check(done)["passed"] is False


def _report(*failed: str) -> dict:
    checks = [{"id": ident, "passed": False, "message": "m", "remediation": ""} for ident in failed]
    return {"healthy": not failed, "checks": checks}


@pytest.mark.parametrize(
    ("failed", "code", "both"),
    [
        (("prompt_file_present", "embed_running"), 1, True),
        (("prompt_file_present",), 1, False),
        (("embed_running",), 2, False),
    ],
)
def test_the_first_line_says_when_both_kinds_failed(failed, code, both) -> None:
    report = _report(*failed)
    first = doctor._text(report).splitlines()[0]
    assert doctor._exit_code(report) == code
    assert ("both an identity check and a part two state check failed" in first) is both
