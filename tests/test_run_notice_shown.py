"""A ``run.notice`` is short, and a client shows it as run output (design record Decision 9).

The bridge's notices about a reply fit the type's 2,000 characters whatever the core said, and
the CLI's two readers of events (``rooms history`` and ``messages watch``) mark a notice, and
a run-marked post, as run output rather than as somebody's words.
"""

from __future__ import annotations

from culture_chat.bridge import posts
from culture_chat.cli._commands import messages, rooms

RUN_ID = "thor-alice.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"
BRIDGE = {"kind": "agent", "id": "thor-bridge"}


def _notice(text: str) -> dict:
    data = {"text": text, "thread": "thor.E.2", "reply_to": "thor.E.3", "run_id": RUN_ID}
    return {
        "id": "thor.E.4",
        "type": "run.notice",
        "room": "thor.E.1",
        "sender": BRIDGE,
        "data": data,
    }


def test_the_bridges_notices_fit_the_types_2000_characters() -> None:
    long = "x" * 5000
    assert len(posts.refused_text(RUN_ID, "invalid", long)) <= posts.NOTICE_TEXT
    assert len(posts.notice_text(RUN_ID, "thor-bob", "not_an_answer", hint=long)) <= 2000
    assert posts.NOTICE_TEXT == 2000


def test_rooms_history_shows_a_notice_as_run_output() -> None:
    line = rooms._line(_notice("Not passed on to run R: the reply from thor-bob"))
    assert line.startswith(f"thor-bridge [run {RUN_ID} notice]: Not passed on")
    assert "[thread thor.E.2]" in line


def test_rooms_history_marks_a_run_post_as_run_output_too() -> None:
    data = {"text": "Run R ended", "run": {"run_id": RUN_ID, "kind": "result"}}
    post = {
        "id": "thor.E.2",
        "type": "message.post",
        "room": "thor.E.1",
        "sender": BRIDGE,
        "data": data,
    }
    assert rooms._line(post) == f"thor-bridge [run {RUN_ID} result]: Run R ended"


def test_messages_watch_shows_a_notice_as_run_output(capsys) -> None:
    messages._show({"position": 7, "event": _notice("not passed on\x1b[2J")}, False)
    out = capsys.readouterr().out
    assert out == f"7 thor.E.1 thor-bridge [run {RUN_ID} notice]: not passed on\\x1b[2J\n"
