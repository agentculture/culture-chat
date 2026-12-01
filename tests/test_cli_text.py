"""Text-mode CLI output shows control characters of chat text as escapes; --json stays exact."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from culture_chat.cli._text import json_line, visible
from tests.server_support import connect, running_node

# bidi and separator characters are built with chr(), so no source line holds one raw
RLO, LRI, RLM, LSEP, PSEP = (chr(c) for c in (0x202E, 0x2066, 0x200F, 0x2028, 0x2029))
HOSTILE = "hi\x1b[2J\x07 there\nfake line " + RLO + "gnp.exe\x9b\x7f"


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("\x1b[31m", "\\x1b[31m"),
        ("a\nb\tc\r", "a\\nb\\tc\\r"),
        ("\x7f\x85\x9b", "\\x7f\\x85\\x9b"),
        (RLO + "abc" + LRI + RLM, "\\u202eabc\\u2066\\u200f"),
        (LSEP, "\\u2028"),
        ("plain é ünïcode \\ kept", "plain é ünïcode \\ kept"),
    ],
)
def test_visible_shows_controls_and_keeps_ordinary_text(raw: str, shown: str) -> None:
    assert visible(raw) == shown


def test_json_line_is_one_line_and_reads_back_exactly() -> None:
    payload = {"text": HOSTILE + LSEP + PSEP}
    line = json_line(payload)
    assert "\n" not in line
    assert "\x1b" in json.loads(line)["text"]
    assert json.loads(line) == payload


def _cli(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_watch_and_history_escape_chat_text_in_text_mode_only() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("escapes")
            alice.join(room)
            alice.post(room, HOSTILE)
        env = node.env("thor-alice")
        for args in (("messages", "watch", "--count", "3"), ("rooms", "history", room)):
            shown = _cli(env, *args)
            assert shown.returncode == 0, shown.stderr
            assert "\x1b" not in shown.stdout
            assert RLO not in shown.stdout
            assert "\x9b" not in shown.stdout
            assert "hi\\x1b[2J\\x07 there\\nfake line \\u202egnp.exe" in shown.stdout
        exact = _cli(env, "messages", "watch", "--count", "3", "--json")
        assert exact.returncode == 0, exact.stderr
        texts = [
            json.loads(line)["event"]["data"].get("text") for line in exact.stdout.splitlines()
        ]
        assert HOSTILE in texts
