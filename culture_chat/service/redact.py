"""Turn a connection failure into a message with no password and no connection string.

A database driver's error often repeats the address it was given, user and password
included (``postgresql://user:secret@host/db``), or the keyword form
(``host=h password=secret``). Everything the service package prints about such a
failure goes through :func:`describe_failure`: the exception's class name, then its text
with every URL, ``user:secret@host`` pair and ``password``-like keyword value replaced.
Values the caller knows are secret (the password itself) are replaced wherever they
appear, whatever shape the driver wrapped them in.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "<redacted>"
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")
_USERINFO = re.compile(r"[^\s/@'\"]+:[^\s/@'\"]*@")
_KEYWORD = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|sslpassword)\b(\s*[=:]\s*)"
    r"('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|[^\s,;]+)"
)
#: Anything shorter would blank out ordinary words from the message.
_MIN_SECRET = 4


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """``text`` without URLs, user-info, keyword secrets or any of ``secrets``."""
    text = _URL.sub("<connection string redacted>", text)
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
