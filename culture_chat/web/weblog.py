"""What the web program writes to its log (stderr; the journal in a service).

One line per request, per event stream opened and closed, and per chat event written to a page,
so an operator can tell from the log alone what happened and how long it took:

- ``request method=POST path=/api/messages status=200 ms=12 person=1f3a9c2e``
- ``stream opened person=1f3a9c2e``
- ``event position=322 type=message.post lag_ms=41 person=1f3a9c2e`` (``lag_ms``: from the
  node accepting the event to the web program writing it to the page's connection)
- ``stream closed why=replaced seconds=120 events=3 person=1f3a9c2e``

A line never holds a message's text, a query string, a cookie, a header or a person's login:
``person`` is the first 8 hex digits of the SHA-256 of the login (``culture-chat web tag
<login>`` is not built; an operator computes it). ``/health`` is not logged.
"""

from __future__ import annotations

import hashlib
import sys
import time

QUIET_PATHS = ("/health",)


def tag(login: str) -> str:
    """The short, stable stand-in for a person's login in the log; ``-`` for nobody."""
    return hashlib.sha256(login.encode("utf-8")).hexdigest()[:8] if login else "-"


def log(line: str) -> None:
    print(f"culture-chat web: {line}", file=sys.stderr, flush=True)


def request(method: str, path: str, status: int, started: float, login: str) -> None:
    """One request's line; ``started`` is ``time.monotonic()`` when its dispatch began."""
    if path in QUIET_PATHS:
        return
    spent = round((time.monotonic() - started) * 1000)
    log(f"request method={method} path={path} status={status} ms={spent} person={tag(login)}")


def lag_ms(wall_ms: object) -> int | None:
    """Milliseconds since the node accepted an event, from the event's own clock reading."""
    if not isinstance(wall_ms, int | float):
        return None
    return round(time.time() * 1000 - wall_ms)
