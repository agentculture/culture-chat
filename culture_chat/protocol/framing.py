"""Frames on a connection: one JSON object per line, UTF-8, at most 1 MiB (protocol "Transport")."""

from __future__ import annotations

import json
from typing import Any

MAX_LINE = 1024 * 1024  # bytes, the terminating newline included
MAX_SIGNING_INPUT = 64 * 1024


class FrameError(ValueError):
    """A line that is not one JSON object, or is too long. ``code`` is the error code to send."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def encode(frame: dict[str, Any]) -> bytes:
    """One frame as its line."""
    line = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(line) > MAX_LINE:
        raise FrameError("too_large", "a frame is longer than 1 MiB")
    return line


def decode(line: bytes) -> dict[str, Any]:
    """One line as a frame; raises :class:`FrameError`."""
    if len(line) > MAX_LINE:
        raise FrameError("too_large", "a frame is longer than 1 MiB")
    try:
        frame = json.loads(line.decode("utf-8"))
    except ValueError as err:  # UnicodeDecodeError is a ValueError
        raise FrameError("invalid", f"not one JSON object: {err.__class__.__name__}") from None
    if not isinstance(frame, dict):
        raise FrameError("invalid", "a frame is a JSON object")
    return frame
