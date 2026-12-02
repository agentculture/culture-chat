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
#: Group 1 is the run of non-letters a scheme cannot start with; like ``_USERINFO`` this starts
#: only at the beginning of a run of scheme characters, so a long run is read once.
_URL = re.compile(r"(?<![A-Za-z0-9+.\-])([0-9+.\-]*)[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")
#: Starts only at the beginning of a run of user-info characters and only when the run ends
#: in ``@``, so the match is found in one pass (a start at every character, each scanning
#: the rest of the run, took cubic time on a long run holding many colons).
_USERINFO = re.compile(r"(?<![^\s/@'\"])(?=[^\s/@'\"]*@)[^\s/@'\"]+:[^\s/@'\"]*@")
_KEYWORD = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|sslpassword)\b(\s*[=:]\s*)"
    r"('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|[^\s,;]+)"
)
#: Anything shorter would blank out ordinary words from the message.
_MIN_SECRET = 4


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """``text`` without URLs, user-info, keyword secrets or any of ``secrets``."""
    text = _URL.sub(lambda m: m.group(1) + "<connection string redacted>", text)
    text = _USERINFO.sub(f"{REDACTED}@", text)
    text = _KEYWORD.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    for secret in sorted((s for s in secrets if len(s) >= _MIN_SECRET), key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    return text


def describe_failure(err: BaseException, secrets: Iterable[str] = ()) -> str:
    """One line for a log, an error or a doctor report: the class and the redacted text."""
    detail = redact(str(err), secrets).strip()
    name = type(err).__name__
    return f"{name}: {detail}" if detail else name
