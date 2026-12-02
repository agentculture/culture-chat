"""Make chat text safe to print on a terminal, one line at a time.

Message text, sender names, room names and refusal details come from other
participants: printed as they are, an escape sequence would act on the reader's
terminal, a bidi override would reorder what is shown, and a newline would break
the one-line-per-event format. :func:`visible` shows such characters instead of
sending them. Text mode only: ``--json`` output stays the exact data.

Shape cited from culture-agents' ``culture_agents/cli/_text.py`` (cite, don't import),
with the bidi controls added.
"""

from __future__ import annotations

import json
import re
from typing import Any

_NAMED = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}

#: C0 controls, DEL, C1 controls, the Unicode line and paragraph separators, the bidi
#: controls (marks, embeddings, overrides, isolates) and lone surrogates.
_UNSAFE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]"
)

#: What ``json.dumps(ensure_ascii=False)`` leaves raw although a line reader or a
#: terminal treats it specially, or it cannot be encoded at all.
_JSON_RAW = re.compile(r"[\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


def _shown(match: re.Match[str]) -> str:
    char = match.group(0)
    if char in _NAMED:
        return _NAMED[char]
    code = ord(char)
    return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"


def visible(value: Any) -> str:
    """*value* as text with every control character shown, never sent.

    ``ESC`` becomes the four characters ``\\x1b``, a newline ``\\n``, a right-to-left
    override ``\\u202e``. Ordinary Unicode and a backslash already in the text are
    left as they are, so the result is for reading, not a reversible encoding.
    """
    return _UNSAFE.sub(_shown, value if isinstance(value, str) else str(value))


def json_line(payload: Any) -> str:
    """*payload* as JSON on exactly one line; the data is exact.

    The characters in :data:`_JSON_RAW` are written as JSON ``\\uXXXX`` escapes, which
    every JSON parser reads back as the same character.
    """
    text = json.dumps(payload, ensure_ascii=False)
    return _JSON_RAW.sub(lambda match: f"\\u{ord(match.group(0)):04x}", text)


def run_label(event: dict[str, Any]) -> str:
    """`` [run <id> <kind>]`` for run output, else empty: a ``run.notice`` (kind ``notice``)
    or a ``message.post`` that carries ``run`` (``question`` or ``result``).

    Run output is untrusted text from the run bridge; the label tells a reader that it is
    not somebody's words, and never a mention (design record Decision 9).
    """
    data = event.get("data") or {}
    if event.get("type") == "run.notice":
        return f" [run {data.get('run_id', '?')} notice]"
    run = data.get("run") if event.get("type") == "message.post" else None
    if isinstance(run, dict):
        return f" [run {run.get('run_id', '?')} {run.get('kind', '?')}]"
    return ""
