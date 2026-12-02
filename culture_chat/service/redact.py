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


def _userinfo(text: str) -> str:
    """``text`` with each ``user:secret`` that stands before an ``@`` replaced."""
    out: list[str] = []
    done = 0
    for run in _RUN.finditer(text):
        end = run.end()
        if text[end : end + 1] == "@" and ":" in run.group()[1:]:
            out.append(text[done : run.start()])
            out.append(REDACTED)
            done = end
    out.append(text[done:])
    return "".join(out)


_KEYWORD = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|sslpassword)\b(\s*[=:]\s*)"
    r"('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|[^\s,;]+)"
)
#: Anything shorter would blank out ordinary words from the message.
_MIN_SECRET = 4


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """``text`` without URLs, user-info, keyword secrets or any of ``secrets``."""
    text = _userinfo(_urls(text))
    text = _KEYWORD.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    for secret in sorted((s for s in secrets if len(s) >= _MIN_SECRET), key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    return text


def describe_failure(err: BaseException, secrets: Iterable[str] = ()) -> str:
    """One line for a log, an error or a doctor report: the class and the redacted text."""
    detail = redact(str(err), secrets).strip()
    name = type(err).__name__
    return f"{name}: {detail}" if detail else name
