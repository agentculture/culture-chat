"""What the web program writes to its log (stderr; the journal in a service).

One line per request, per event stream opened and closed, and per chat event written to a page,
so an operator can tell from the log alone what happened and how long it took:

- ``request method=POST path=/api/messages status=200 ms=12 person=1f3a9c2e``
- ``request refused status=400`` (a request the program could not read: no method or path)
- ``stream opened person=1f3a9c2e``
- ``event position=322 type=message.post lag_ms=41 person=1f3a9c2e``
- ``stream closed why=replaced seconds=120 events=3 person=1f3a9c2e``

``lag_ms`` is the time from the event's own clock reading to the web program writing it to the
page's connection. The reading is taken by the node that made the event: for an event of this
node that is the delay inside this machine; for one that came over a link it also holds the
link's delay and the difference between the two machines' clocks, and can be negative. ``-``
when the event carries no reading.

A line never holds a message's text, a query string, a cookie, a header or a person's login.
``person`` is the first 8 hex digits of the SHA-256 of the login: a stand-in, not a secret.
Anyone who holds the log and can guess a login can compute its stand-in, and the same person
has the same one on every node. ``/health`` is not logged.

A line is handed to one writing thread and never waits for stderr: a slow journal cannot hold
a request or a stream. At most :data:`PENDING` lines wait; past that lines are dropped and the
next line written says how many (``dropped=N``).
"""

from __future__ import annotations

import atexit
import hashlib
import queue
import sys
import threading
import time

QUIET_PATHS = ("/health",)
#: The most lines that wait for the writing thread.
PENDING = 10_000

_lines: queue.Queue[str | None] = queue.Queue(PENDING)
_state = {"dropped": 0, "thread": None}
_lock = threading.Lock()


def _write() -> None:
    while True:
        line = _lines.get()
        if line is None:
            return
        with _lock:
            dropped, _state["dropped"] = _state["dropped"], 0
        tail = f" dropped={dropped}" if dropped else ""
        try:
            print(f"culture-chat web: {line}{tail}", file=sys.stderr, flush=True)
        except (OSError, ValueError):  # stderr is gone: nothing more can be said
            return


def _stop() -> None:
    """At exit: let the thread write what waits (bounded), then end it."""
    thread = _state["thread"]
    if thread is None:
        return
    try:
        _lines.put_nowait(None)
    except queue.Full:
        return
    thread.join(2.0)


def _start() -> None:
    with _lock:
        if _state["thread"] is None:
            _state["thread"] = threading.Thread(target=_write, name="weblog", daemon=True)
            _state["thread"].start()
            atexit.register(_stop)


def tag(login: str) -> str:
    """The short, stable stand-in for a person's login in the log; ``-`` for nobody."""
    return hashlib.sha256(login.encode("utf-8")).hexdigest()[:8] if login else "-"


def log(line: str) -> None:
    """Queue one line for the writing thread; never waits, drops when :data:`PENDING` wait."""
    if _state["thread"] is None:
        _start()
    try:
        _lines.put_nowait(line)
    except queue.Full:
        with _lock:
            _state["dropped"] += 1


def request(method: str, path: str, status: int, started: float, login: str) -> None:
    """One request's line; ``started`` is ``time.monotonic()`` when its dispatch began."""
    if path in QUIET_PATHS:
        return
    spent = round((time.monotonic() - started) * 1000)
    log(f"request method={method} path={path} status={status} ms={spent} person={tag(login)}")


def lag_ms(wall_ms: object) -> int | str:
    """Milliseconds since the event's own clock reading; ``-`` when it carries none."""
    if isinstance(wall_ms, bool) or not isinstance(wall_ms, int | float):
        return "-"
    return round(time.time() * 1000 - wall_ms)
