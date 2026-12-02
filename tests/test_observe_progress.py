"""A program whose loop hangs reads as not responding, never as running (review finding).

The heartbeat thread rewrites a program's state file every second whether or not its loop moves,
so the loop stamps its own progress (``Reporter.progress``) and the reader judges "running" by
that stamp: past the bound the loop stated plus a margin, the program is "not responding since N
seconds" and its values are labelled old.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from culture_chat.observe import files, report


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def _reporter(tmp_path: Path, clock: Clock) -> files.Reporter:
    reporter = files.Reporter(tmp_path, files.EMBED_FILE, clock)
    reporter.progress(2.0)
    reporter.put({"waiting": 3, "holding": False}, force=True)
    return reporter


def test_a_loop_within_its_stated_bound_is_running(tmp_path: Path) -> None:
    clock = Clock()
    reporter = _reporter(tmp_path, clock)
    clock.now += 2.0 + files.PASS_SECONDS  # the bound, not past it with the margin
    reporter.beat()
    seen = files.view(tmp_path, files.EMBED_FILE, clock.now)
    assert seen["running"] is True
    assert seen["why_not"] == ""


def test_a_loop_past_its_bound_and_margin_is_not_responding(tmp_path: Path) -> None:
    clock = Clock()
    reporter = _reporter(tmp_path, clock)
    quiet = 2.0 + files.PASS_SECONDS + files.PROGRESS_MARGIN + 1
    clock.now += quiet
    reporter.beat()  # the heartbeat wrote just now
    seen = files.view(tmp_path, files.EMBED_FILE, clock.now)
    assert seen["seen_s_ago"] == 0
    assert seen["running"] is False
    assert seen["why_not"] == f"not responding since {round(quiet)} seconds"
    assert seen["values_s_ago"] == round(quiet, 1)
    assert seen["fields"] == {"waiting": 3, "holding": False}


def test_the_text_and_the_doctor_label_the_values_old(tmp_path: Path) -> None:
    clock = Clock()
    reporter = _reporter(tmp_path, clock)
    clock.now += 2.0 + files.PASS_SECONDS + files.PROGRESS_MARGIN + 30
    reporter.beat()
    found = report.collect(tmp_path, clock.now)
    line = report.lines(found)[1]
    assert line.startswith("embed: not running (not responding since ")
    assert "its values are old, from 97 s ago" in line
    assert "3 waiting then" in line
    check = {c["id"]: c for c in report.checks(found)}["embed_running"]
    assert check["passed"] is False


def test_a_new_stamp_brings_it_back(tmp_path: Path) -> None:
    clock = Clock()
    reporter = _reporter(tmp_path, clock)
    clock.now += 500
    reporter.progress(2.0)
    reporter.beat()
    assert files.view(tmp_path, files.EMBED_FILE, clock.now)["running"] is True


def test_a_file_with_no_stamp_is_judged_by_its_writes_as_before(tmp_path: Path) -> None:
    files.write(tmp_path, files.NODE_FILE, {"failing": None})
    seen = files.view(tmp_path, files.NODE_FILE)
    assert seen["running"] is True
    assert seen["values_s_ago"] == seen["seen_s_ago"]


def test_a_blocked_loop_with_the_heartbeat_running_reads_not_responding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's probe in real time, with the bounds made short: the heartbeat thread runs,
    the loop stamps once, puts once, then blocks."""
    monkeypatch.setattr(files, "PASS_SECONDS", 0.5)
    monkeypatch.setattr(files, "PROGRESS_MARGIN", 0.5)
    reporter = files.Reporter(tmp_path, files.EMBED_FILE)
    reporter.start()
    try:
        reporter.progress(0.0)
        reporter.put({"waiting": 1}, force=True)
        time.sleep(2.5)  # blocked: no stamp; the heartbeat keeps writing
        seen = files.view(tmp_path, files.EMBED_FILE)
    finally:
        reporter.stop()
    assert seen["seen_s_ago"] < 1.5
    assert seen["running"] is False
    assert seen["why_not"].startswith("not responding since ")
