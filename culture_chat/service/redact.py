"""Turn a connection failure into a message with no password and no connection string.

A database driver's error often repeats the address it was given, user and password
included (``postgresql://USER:PASSWORD@HOST/DB``), or the keyword form
(``host=h password=secret``). Everything the service package prints about such a
failure goes through :func:`describe_failure`: the exception's class name, then its text
with every URL, ``USER:PASSWORD@HOST`` pair and ``password``-like keyword value replaced.
Values the caller knows are secret (the password itself) are replaced wherever they
appear, whatever shape the driver wrapped them in.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "<redacted>"
URL_MARK = "<connection string redacted>"
_SCHEME = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")
_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_URL_END = frozenset(" \t\n\r\f\v'\"<>")
#: A run of characters that can be the ``user:secret`` before an ``@``: one character class,
#: repeated, so the scan is linear.
_RUN = re.compile(r"[^\s/@'\"]+")


def _urls(text: str) -> str:
    """``text`` with each ``scheme://rest`` replaced; one pass, no backtracking."""
    out: list[str] = []
    done = 0
    at = text.find("://")
    while at != -1:
        start = at
        while start > done and text[start - 1] in _SCHEME:
            start -= 1
        while start < at and text[start] not in _LETTERS:
            start += 1  # a scheme starts with a letter; digits and signs before it stay
        end = at + 3
        while end < len(text) and text[end] not in _URL_END:
            end += 1
        if start < at and end > at + 3:
            out.append(text[done:start])
            out.append(URL_MARK)
            done = end
        at = text.find("://", max(end, at + 3))
    out.append(text[done:])
    return "".join(out)


#: A run of characters with no space and no quote: a ``user:secret@host`` shows up inside one.
#: One character class, repeated, so the scan is linear.
_TOKEN = re.compile(r"[^\s'\"]+")


def _userinfo(text: str) -> str:
    """``text`` with each ``user:secret`` that stands before an ``@`` replaced.

    The secret may hold ``/`` and ``@``, so it ends at the LAST ``@`` of the token: a host
    name has none.
    """
    out: list[str] = []
    done = 0
    for token in _TOKEN.finditer(text):
        at = token.group().rfind("@")
        if at > 0 and ":" in token.group()[1:at]:
            out.append(text[done : token.start()])
            out.append(REDACTED)
            done = token.start() + at
    out.append(text[done:])
    return "".join(out)


#: The keyword and what follows it up to the value: a quote (the JSON form), ``=`` or ``:``.
#: Nothing may precede the keyword, so ``PGPASSWORD`` and ``db_password`` are found too. The
#: value is scanned by hand (:func:`_value_end`): no pattern here can backtrack.
_KEYWORD = re.compile(
    r"(?i)(?:password|passwd|pwd|secret|token|api[_-]?key|sslpassword)[\"']?\s*[=:]\s*"
)
_UNQUOTED_END = frozenset(" \t\n\r\f\v,;")
#: Anything shorter would blank out ordinary words from the message when replaced in place.
_MIN_SECRET = 4


def _close(text: str, start: int, quote: str) -> int:
    """The index of the quote that closes the string opened before ``start``, or -1."""
    i = start
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == quote:
            return i
        else:
            i += 1
    return -1


def _value_end(text: str, start: int, no_close: dict[str, int]) -> int:
    """The index just past the value that begins at ``start``."""
    quote = text[start : start + 1]
    if quote in ("'", '"') and no_close.get(quote, len(text) + 1) > start:
        end = _close(text, start + 1, quote)
        if end != -1:
            return end + 1
        no_close[quote] = start  # no closing quote after this point: do not scan again
    end = start
    while end < len(text) and text[end] not in _UNQUOTED_END:
        end += 1
    return end


def _keywords(text: str) -> str:
    out: list[str] = []
    done = 0
    no_close: dict[str, int] = {}
    found = _KEYWORD.search(text)
    while found:
        end = _value_end(text, found.end(), no_close)
        out.append(text[done : found.end()])
        out.append(REDACTED if end > found.end() else "")
        done = end
        found = _KEYWORD.search(text, max(end, found.end()))
    out.append(text[done:])
    return "".join(out)


def _secrets(text: str, secrets: Iterable[str]) -> str:
    """``text`` without the values the caller knows are secret.

    A secret of ``_MIN_SECRET`` characters or more goes wherever it appears. A shorter one
    (down to one character) goes only as a whole token, never from inside a longer word.
    """
    wanted = sorted({s for s in secrets if s}, key=len, reverse=True)
    for secret in (s for s in wanted if len(s) >= _MIN_SECRET):
        text = text.replace(secret, REDACTED)
    short = [re.escape(s) for s in wanted if len(s) < _MIN_SECRET]
    if short:
        text = re.sub(r"(?<!\w)(?:" + "|".join(short) + r")(?!\w)", REDACTED, text)
    return text


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """``text`` without URLs, user-info, keyword secrets or any of ``secrets``."""
    text = _secrets(text, secrets)
    return _keywords(_userinfo(_urls(text)))


def describe_failure(err: BaseException, secrets: Iterable[str] = ()) -> str:
    """One line for a log, an error or a doctor report: the class and the redacted text."""
    detail = redact(str(err), secrets).strip()
    name = type(err).__name__
    return f"{name}: {detail}" if detail else name
