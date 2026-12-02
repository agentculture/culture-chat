"""The user-info pattern of ``redact`` finds a pair in one pass and still redacts what it did."""

from __future__ import annotations

import time

import pytest

from culture_chat.service.redact import REDACTED, redact

_PW = "-".join(("made", "up", "value"))


@pytest.mark.parametrize(
    "text, gone",
    [
        (f"bad address chat:{_PW}@db.example.invalid", _PW),
        (f"x user:{_PW}@host y", _PW),
        (f"a:b:{_PW}@h", _PW),
        (f"(chat:{_PW}@h)", _PW),
        (f"first a:{_PW}@h then b:{_PW}@h", _PW),
    ],
)
def test_a_user_info_pair_is_still_redacted(text: str, gone: str) -> None:
    out = redact(text)
    assert gone not in out
    assert f"{REDACTED}@" in out


def test_text_without_a_pair_is_left_alone() -> None:
    for text in ("a:b c", "no at sign: here", "user@host", "a:b/c@d"):
        assert redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "a:" * 100_000,  # a long run of colons, never an `@`
        ":" * 200_000 + " ",
        "a" * 200_000,
        ("a:" * 50_000) + "@" + ("b:" * 50_000),  # one long pair
    ],
)
def test_a_long_adversarial_input_is_redacted_in_linear_time(text: str) -> None:
    started = time.monotonic()
    redact(text)
    # The earlier pattern needed cubic time here (seconds for 2000 characters); the bound is
    # far above what a linear pass takes, so a slow machine cannot trip it.
    assert time.monotonic() - started < 10


def test_a_url_after_leading_digits_is_redacted_as_before() -> None:
    out = redact("see 1http://u:" + _PW + "@h/db now")
    assert out == "see 1<connection string redacted> now"
    assert _PW not in redact("x postgresql://c:" + _PW + "@h/d y")
