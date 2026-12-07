"""The help text says what callers met without it, the same in ``explain`` and in ``--help``;
``learn`` says what a bare ``culture-chat`` does; ``doctor`` shows a skipped check as skipped."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from culture_chat.cli import _build_parser, main
from culture_chat.cli._commands import doctor
from culture_chat.explain import resolve


def _flat(text: str) -> str:
    """Text with its line breaks and runs of spaces made single spaces, as a reader sees it."""
    return " ".join(text.split())


def _help(*path: str) -> str:
    parser: argparse.ArgumentParser = _build_parser()
    for name in path:
        sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        parser = sub.choices[name]
    return _flat(parser.format_help())


def _explain(*path: str) -> str:
    return _flat(resolve(path))


#: (verb path, a phrase its explain entry and its --help both carry)
_BOTH_SAY = [
    (("messages", "post"), "16,000 characters"),
    (("messages", "post"), "characters, not bytes"),
    (("messages", "post"), "an agent of a node it trusts"),
    (("messages", "post"), "a person who holds a grant for the room"),
    (("messages", "close-thread"), "root's sender or the room's owner"),
    (("messages", "close-thread"), "already closed is refused (`thread_closed`)"),
    (("messages", "watch"), "not an event id"),
    (("messages", "watch"), "a whole number from 0"),
    (("rooms", "list"), "only when the room has one"),
    (("rooms", "list"), "first column is the room id"),
    (("rooms", "threads"), "last activity"),
    (("rooms", "threads"), "UTC"),
    (("presence", "set"), "at most 200 characters"),
    (("presence", "set"), "unless another session of yours is open"),
]


@pytest.mark.parametrize(("path", "phrase"), _BOTH_SAY)
def test_explain_and_help_say_the_same_thing(path, phrase) -> None:
    plain = phrase.replace("`", "")
    assert plain in _help(*path).replace("`", "")
    assert plain in _explain(*path).replace("`", "")


def test_the_status_is_said_to_be_lost_when_presence_set_exits() -> None:
    assert "is lost the same way" in _explain("presence", "set")
    assert "lost when this command exits" in _help("presence", "set")


def test_a_room_id_is_told_from_an_event_id_where_both_are_met() -> None:
    for path in [("rooms",), ("messages", "post"), ("messages", "close-thread")]:
        assert "the room id is the id of the room's `room.create` event" in _explain(*path)
    assert "not a message id" in _help("rooms", "join")
    assert "the root id is a message id" in _explain("rooms", "threads")


def test_learn_says_what_a_bare_culture_chat_does(capsys) -> None:
    assert main(["learn"]) == 0
    assert "with no arguments prints its usage to stdout and exits 0" in _flat(
        capsys.readouterr().out
    )
    assert main(["learn", "--json"]) == 0
    assert "exits 0" in json.loads(capsys.readouterr().out)["no_arguments"]
    assert "prints its usage to stdout and exits 0" in _explain("learn")
    assert main([]) == 0  # unchanged: usage, exit 0


def _doctor(argv: list[str], tmp_path: Path, monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.setattr(doctor, "find_culture_yaml", lambda: None)
    places = ["--state-dir", str(tmp_path), "--unit-dir", str(tmp_path), "--node", "thor"]
    code = main(["doctor", *places, *argv])
    return code, capsys.readouterr().out


def test_doctor_shows_a_skipped_check_as_skipped(tmp_path, monkeypatch, capsys) -> None:
    code, out = _doctor([], tmp_path, monkeypatch, capsys)
    assert code == 0
    assert out.splitlines()[0] == "culture-chat doctor: healthy (1 check skipped)"
    assert "[skip] source_checkout:" in out
    assert "[ok] source_checkout" not in out


def test_doctor_json_gives_every_check_a_status(tmp_path, monkeypatch, capsys) -> None:
    code, out = _doctor(["--json"], tmp_path, monkeypatch, capsys)
    report = json.loads(out)
    assert code == 0
    assert report["healthy"] is True
    statuses = {c["id"]: c["status"] for c in report["checks"]}
    assert statuses["source_checkout"] == "skipped"
    assert set(statuses.values()) <= {"ok", "skipped"}


def test_a_failed_check_with_a_skipped_one_is_still_a_failure() -> None:
    report = {
        "healthy": False,
        "checks": [
            {"id": "source_checkout", "passed": True, "status": "skipped", "message": "m"},
            {"id": "embed_running", "passed": False, "message": "m", "remediation": "r"},
        ],
    }
    text = doctor._text(report)
    assert text.splitlines()[0] == "culture-chat doctor: unhealthy (1 check skipped)"
    assert "[FAIL] embed_running: m" in text
    assert doctor._exit_code(report) == 2
