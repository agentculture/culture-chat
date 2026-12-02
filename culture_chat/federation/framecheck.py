"""The check of an event frame's envelope against ``contract/link.json``."""

from __future__ import annotations

from typing import Any

from culture_chat.protocol.contract import validator


def frame_problem(frame: dict[str, Any]) -> str | None:
    """Why an event frame breaks ``link.json``, outside its ``event``; ``None`` when it does not.

    The event itself is judged by :func:`checks.check`, so a bad event is refused
    (``invalid``) and the link stays up; a bad frame around it is a protocol error.
    """
    for err in validator("link.json#/$defs/event").errors(frame):
        if err.path[:1] != ("event",):
            return f"{err.keyword} at {list(err.path)}: {err.message}"[:200]
    return None
