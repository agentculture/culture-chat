"""The user-info pattern of ``redact`` finds a pair in one pass and still redacts what it did."""

from __future__ import annotations

import time

import pytest

from culture_chat.service.redact import REDACTED, describe_failure, redact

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
    for text in ("a:b c", "no at sign: here", "user@host"):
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


_KEYS = ("PG" + "PASSWORD", "db_" + "password", "my-" + "token", "API_" + "KEY")


@pytest.mark.parametrize("key", _KEYS)
def test_a_keyword_inside_a_longer_name_is_redacted(key: str) -> None:
    out = redact(f"env {key}={_PW} next")
    assert _PW not in out
    assert out.endswith(" next")


def test_a_json_member_is_redacted() -> None:
    key = "pass" + "word"
    out = redact('{"' + key + '": "' + _PW + '", "user": "chat"}')
    assert _PW not in out
    assert '"user": "chat"' in out


@pytest.mark.parametrize("tail", ["pa/ss", "p@ss", "p/a@s/s", "p:q"])
def test_a_secret_in_user_info_ends_at_the_last_at_sign(tail: str) -> None:
    secret = _PW + tail
    out = redact(f"fail chat:{secret}@db.example.invalid more")
    assert out == f"fail {REDACTED}@db.example.invalid more"


def test_a_short_explicit_secret_goes_as_a_whole_token_only() -> None:
    assert redact("login x1 failed for x1.", ["x1"]) == f"login {REDACTED} failed for {REDACTED}."
    assert redact("a longer max1mum word", ["x1"]) == "a longer max1mum word"
    assert redact("abcd-wxyz", ["abcd"]) == f"{REDACTED}-wxyz"
    assert redact("preabcdpost", ["abcd"]) == f"pre{REDACTED}post"
    assert redact("a b", ["a"]) == f"{REDACTED} b"


def test_describe_failure_removes_an_explicit_secret() -> None:
    out = describe_failure(RuntimeError("rejected 7q"), ["7q"])
    assert out == f"RuntimeError: rejected {REDACTED}"


def test_the_keyword_scan_never_rescans_after_a_failed_quote_search(monkeypatch) -> None:
    from culture_chat.service import redact as mod

    failed = []
    real = mod._close

    def counting(text: str, start: int, quote: str) -> int:
        end = real(text, start, quote)
        if end == -1:
            failed.append(start)
        return end

    monkeypatch.setattr(mod, "_close", counting)
    text = ("pass" + "word='x ") * 2001  # the quotes pair up; the last one never closes
    out = redact(text)
    assert out.count(REDACTED) == 1001
    assert len(failed) == 1  # one failed search for the quote character, never one per keyword
