"""A bad flag value is a usage error naming the flag, and a node's refusal gets a hint that is
true for the verb that was refused (live testers' reports against 0.14.3)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

import pytest

from culture_chat.cli import _build_parser, main
from culture_chat.cli._refusals import remedy, verb_path
from tests.server_support import running_node

_BUG_HINT = "file a bug"

#: (argv before the bad flag, the flag, a value it does not take)
_BAD_VALUES = [
    (["messages", "watch"], "--timeout", "-3"),
    (["messages", "watch"], "--timeout", "0"),
    (["messages", "watch"], "--timeout", "nan"),
    (["messages", "watch"], "--timeout", "inf"),
    (["messages", "watch"], "--timeout", "soon"),
    (["messages", "watch"], "--after", "-5"),
    (["messages", "watch"], "--after", "notanumber"),
    (["messages", "watch"], "--after", "1.5"),
    (["messages", "watch"], "--count", "0"),
    (["messages", "watch"], "--count", "x"),
    (["rooms", "list"], "--timeout", "-1"),
    (["messages", "post", "r", "t"], "--timeout", "0"),
    (["bridge", "run"], "--core-timeout", "0"),
    (["bridge", "run"], "--poll", "-1"),
    (["service", "start"], "--settle", "-1"),
    (["service", "start"], "--settle", "nan"),
]


def _usage_error(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 1
    shown = capsys.readouterr()
    assert shown.out == ""
    return shown.err


@pytest.mark.parametrize(("before", "flag", "value"), _BAD_VALUES)
@pytest.mark.parametrize("joined", [False, True])
def test_a_bad_numeric_value_is_a_usage_error_naming_the_flag(
    before, flag, value, joined, capsys
) -> None:
    argv = [*before, f"{flag}={value}"] if joined else [*before, flag, value]
    err = _usage_error(argv, capsys)
    assert f"error: argument {flag}: takes " in err
    assert repr(value) in err
    assert "hint:" in err
    assert _BUG_HINT not in err


@pytest.mark.parametrize(("before", "flag", "value"), _BAD_VALUES[:3])
def test_a_bad_numeric_value_in_json_mode_is_one_json_error(before, flag, value, capsys) -> None:
    err = _usage_error([*before, "--json", f"{flag}={value}"], capsys)
    shown = json.loads(err)
    assert shown["code"] == 1
    assert flag in shown["message"]
    assert "takes" in shown["message"]
    assert _BUG_HINT not in shown["remediation"]


def test_good_numeric_values_parse_to_numbers() -> None:
    args = _build_parser().parse_args(
        ["messages", "watch", "--timeout", "0.5", "--after", "0", "--count", "3"]
    )
    assert (args.timeout, args.after, args.count) == (0.5, 0, 3)
    assert _build_parser().parse_args(["messages", "watch"]).timeout == 10.0
    assert _build_parser().parse_args(["rooms", "list"]).timeout == 30.0


@pytest.mark.parametrize(
    ("path", "detail", "named", "takes"),
    [
        (("messages", "post"), "minLength at ['text']: '' is shorter than 1", "<text>", "16,000"),
        (
            ("messages", "post"),
            "maxLength at ['text']: string longer than 16000",
            "<text>",
            "16,000",
        ),
        (("messages", "post"), "pattern at ['room']: 'x' does not match", "<room>", "room id"),
        (("messages", "post"), "thread thor.A.2 is not a message of this room", "--thread", "id"),
        (
            ("messages", "post"),
            "reply_to thor.A.2 is not a message of this room",
            "--reply-to",
            "not a room id",
        ),
        (("messages", "close-thread"), "pattern at ['thread']: 'bad'", "<thread>", "message"),
        (("messages", "watch"), "pattern at ['rooms', 0]: 'bad'", "--room", "room id"),
        (("rooms", "history"), "pattern at ['rooms', 0]: 'bad'", "<room>", "room id"),
        (("rooms", "create"), "pattern at ['name']: 'Bad'", "<name>", "a-z"),
        (("presence", "set"), "maxLength at ['status']: string longer than 200", "--status", "200"),
    ],
)
def test_an_invalid_refusal_names_the_argument(path, detail, named, takes) -> None:
    hint = remedy("invalid", detail, path)
    assert f"the argument {named} was refused" in hint
    assert takes in hint


def test_an_invalid_refusal_the_cli_cannot_place_points_at_explain() -> None:
    hint = remedy("invalid", "this node already holds a room named general", ("rooms", "create"))
    assert hint == "see: culture-chat explain rooms create"


def test_the_not_permitted_hint_is_true_for_each_verb() -> None:
    close = remedy("not_permitted", "only the root's sender ...", ("messages", "close-thread"))
    assert "root's sender or the room's owner" in close
    assert "participant" not in close
    leave = remedy("not_permitted", "only the participant ...", ("rooms", "leave"))
    assert "only the room's owner removes another member" in leave
    assert "root's sender" not in leave
    members = remedy("not_permitted", "this session may not reach that room", ("rooms", "members"))
    assert "root's sender" not in members
    assert "explain rooms members" in members


def _cli(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _hint(done: subprocess.CompletedProcess) -> str:
    assert done.returncode == 1, done.stderr
    return next(line for line in done.stderr.splitlines() if line.startswith("hint:"))


def test_refusals_against_a_node_carry_the_right_hint() -> None:
    with running_node() as node:
        alice, bob = node.env("thor-alice"), node.env("thor-bob")
        room = json.loads(_cli(alice, "rooms", "create", "general", "--json").stdout)["room"]
        assert _cli(alice, "rooms", "join", room).returncode == 0
        assert _cli(bob, "rooms", "join", room).returncode == 0
        root = _cli(alice, "messages", "post", room, "hello").stdout.strip()

        close = _hint(_cli(bob, "messages", "close-thread", room, root))
        assert "root's sender or the room's owner" in close
        assert "participant" not in close
        remove = _hint(_cli(bob, "rooms", "leave", room, "--participant", "thor-alice"))
        assert "root's sender" not in remove
        empty = _hint(_cli(alice, "messages", "post", room, ""))
        assert "<text>" in empty
        assert "16,000" in empty
        wrong = _cli(alice, "messages", "post", room, "hi", "--thread", room, "--json")
        assert "--thread" in json.loads(wrong.stderr)["remediation"]

        threads = _cli(alice, "rooms", "threads", room)
        assert threads.returncode == 0, threads.stderr
        assert f"{root}  thor-alice  0 replies  last 20" in threads.stdout
        assert threads.stdout.rstrip().endswith("Z")


def test_the_timeout_flag_no_longer_reaches_the_socket() -> None:
    env = dict(os.environ, CULTURE_CHAT_AGENT="thor-alice", CULTURE_CHAT_CREDENTIAL="x" * 32)
    done = _cli(env, "messages", "watch", "--timeout", "-3", "--json")
    assert done.returncode == 1
    assert done.stdout == ""
    assert "ValueError" not in done.stderr
    assert json.loads(done.stderr)["message"].startswith("argument --timeout: takes seconds")


def test_the_verb_path_and_the_other_codes() -> None:
    assert verb_path(argparse.Namespace()) == ()
    assert verb_path(argparse.Namespace(command="doctor")) == ("doctor",)
    shown = argparse.Namespace(command="rooms", rooms_command="join")
    assert verb_path(shown) == ("rooms", "join")
    assert remedy("not_member", "", ("messages", "post")).startswith("join first")
    assert "room id" in remedy("unknown_room", "", ("rooms", "join"))
    assert remedy("odd", "", ()) == "see: culture-chat explain <noun> <verb>"


def test_the_hint_is_true_for_a_second_close_a_mention_and_an_archived_room() -> None:
    close = remedy("thread_closed", "the thread is already closed", ("messages", "close-thread"))
    assert "closed already" in close
    assert "post outside" not in close
    posted = remedy("thread_closed", "the thread is closed", ("messages", "post"))
    assert "post outside the thread" in posted
    mention = remedy(
        "invalid",
        "the mention of thor-nobody: this node (thor) holds no agent account of that name",
        ("messages", "post"),
    )
    assert mention.startswith("the argument --mention was refused")
    archived = remedy("not_permitted", "the room is archived", ("messages", "post"))
    assert "grant" not in archived
