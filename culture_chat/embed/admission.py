"""The model gateway's admission signal, read as "send" or "do not send".

The gateway's ``GET /status`` carries four top-level fields (lobes-cli 0.99.0, issue 346, as
culture-agents reads them in ``core/src/runs/gateway.ts``): ``admit`` (a boolean), ``at`` (RFC
3339), ``stale_after_s`` (a positive number) and, on a hold, ``reason``. Only a fresh, well-formed
``admit: true`` lets a request go. Everything else is "do not send": a hold, a status with no
``admit`` (a gateway without the signal), a field of the wrong type, a sample older than
``stale_after_s`` or stamped more than :data:`FUTURE_SKEW_S` ahead, a body that is not a JSON
object. The shape was read from the gateway's documentation, NOT from a live gateway.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

FUTURE_SKEW_S = 5.0
_RFC3339 = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:[Zz]|[+-]\d{2}:\d{2})", re.ASCII
)


@dataclass(frozen=True)
class Admission:
    admit: bool
    reason: str = ""  # why not, in the program's words and the gateway's reason; never a text


def _no(reason: str) -> Admission:
    return Admission(False, reason)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _stamp(text: str) -> float:
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).timestamp()


def read_admission(body: bytes, now: float | None = None) -> Admission:
    """The signal in one ``/status`` body, at ``now`` (seconds since the epoch)."""
    try:
        doc = json.loads(body)
    except ValueError:
        return _no("the gateway's status is not JSON")
    if not isinstance(doc, dict):
        return _no("the gateway's status is not a JSON object")
    if "admit" not in doc:
        return _no("the gateway's status has no admit field (a gateway without the signal)")
    at, window = doc.get("at"), doc.get("stale_after_s")
    well_formed = isinstance(doc["admit"], bool) and isinstance(at, str) and _RFC3339.fullmatch(at)
    if not well_formed or not _number(window) or window <= 0:
        return _no(
            "the gateway's status lacks a boolean admit, an RFC 3339 at and a positive "
            "stale_after_s"
        )
    try:
        age = (datetime.now().timestamp() if now is None else now) - _stamp(at)
    except ValueError:
        return _no("the gateway's status has an unusable at")
    if age > window:
        return _no(f"the gateway's reading is stale: {round(age)}s old, stale after {window}s")
    if age < -FUTURE_SKEW_S:
        return _no("the gateway's reading is stamped in the future")
    if doc["admit"]:
        return Admission(True)
    why = doc.get("reason")
    why = why[:200] if isinstance(why, str) and why else "no reason given"
    why = "".join(c if c.isprintable() else "?" for c in why)  # one log line, nothing more
    return _no(f"the gateway says hold ({why})")
