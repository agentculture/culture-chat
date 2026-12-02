"""The state files of the node and the embed and compact programs, and how a reader judges one.

A file holds one JSON object: the program's own fields plus ``at`` (seconds since the epoch when
it was written), ``pid`` and ``stale_after`` (seconds without a new write after which the program
counts as not running). A program that stops cleanly writes ``stopped: true`` last.

A heartbeat thread rewrites the file every second whether or not the program's loop moves, so
the loop also stamps its own progress (:meth:`Reporter.progress`, at the start of each pass and
before a long bounded call): ``progress_at`` (when) and ``progress_within`` (the longest the
loop may take before its next stamp: the wait it named, plus :data:`PASS_SECONDS` for its
bounded node and database calls). A reader (:func:`view`) says the program runs only when its
file is not marked stopped, its process exists, its last write is not older than
``stale_after`` and its loop stamped progress within ``progress_within`` plus
:data:`PROGRESS_MARGIN`; else the program is "not responding since N seconds" and its fields
are as old as its last progress.

Standard library only; no program's text, secret or address ever goes into a file.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

NODE_FILE = "registry-status.json"
EMBED_FILE = "embed-status.json"
COMPACT_FILE = "compact-status.json"

#: Seconds between two writes of a program that is alive (its heartbeat).
BEAT = 1.0
#: Seconds without a write after which a reader counts a program as not running: more than
#: three heartbeats, chosen, not measured.
STALE_AFTER = 5.0
#: Fewest seconds between two writes caused by changes (a busy loop never writes every pass).
MIN_GAP = 0.5
#: Seconds a program's pass may spend in its bounded node and database calls between two stamps
#: of progress: a node read is bounded at 30 s, a database call at 10 s to connect, 10 s to wait
#: for a pooled connection and 10 s to run. Chosen from those bounds, not measured.
PASS_SECONDS = 60.0
#: Seconds added to a stamp's bound before a reader says the loop is not responding.
PROGRESS_MARGIN = 5.0


def write(
    state: Path, name: str, doc: dict[str, Any], clock: Callable[[], float] = time.time
) -> None:
    """Write ``doc`` (with ``at`` and ``pid``) to ``<state>/<name>``, atomically, mode 0600."""
    body = dict(doc, at=clock(), pid=os.getpid(), stale_after=STALE_AFTER)
    path = state / name
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(body, sort_keys=True) + "\n")
    os.replace(tmp, path)


def _changed(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether anything but a count moved: a hold or a failure is written at once; a count that
    ticks up with every message waits for the next write."""
    keys = (set(before) | set(after)) - {"waiting"}
    return any(before.get(k) != after.get(k) for k in keys)


class Reporter:
    """Keeps one state file current: :meth:`put` the latest fields, :meth:`start` a heartbeat
    thread (for a program whose loop may block for long), :meth:`stop` to write the last one.

    A write that fails (a full disk, a removed directory) is dropped: reporting never stops the
    program it reports on, and a reader then sees the file go stale, which is the truth."""

    def __init__(self, state: Path, name: str, clock: Callable[[], float] = time.time):
        self.state, self.name, self.clock = state, name, clock
        self._doc: dict[str, Any] = {}
        #: The loop's last stamp of progress (``progress_at``, ``progress_within``), if any.
        self._progress: dict[str, float] = {}
        self._last = 0.0
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def put(self, doc: dict[str, Any], *, force: bool = False) -> None:
        with self._lock:
            before, self._doc = self._doc, doc
            if force or _changed(before, doc) or self.clock() - self._last >= MIN_GAP:
                self._write()

    def progress(self, within: float = 0.0) -> None:
        """The loop made progress now; its next stamp comes within ``within`` seconds (the wait
        or the deadline of a long call it is about to make) plus :data:`PASS_SECONDS`. Written
        with the next write (the heartbeat's, within a second)."""
        with self._lock:
            self._progress = {
                "progress_at": self.clock(),
                "progress_within": max(0.0, within) + PASS_SECONDS,
            }

    def start(self) -> None:
        self._thread = threading.Thread(target=self._beat, name="culture-chat-report", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._done.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        with self._lock:
            self._doc = dict(self._doc, stopped=True)
            self._write()

    def _beat(self) -> None:
        while not self._done.wait(BEAT):
            self.beat()

    def beat(self) -> None:
        """One heartbeat: the last document again, with a new ``at`` and the same progress."""
        with self._lock:
            self._write()

    def _write(self) -> None:
        try:
            write(self.state, self.name, dict(self._doc, **self._progress), self.clock)
        except OSError:
            return  # dropped on purpose, see the class text
        self._last = self.clock()


def read(state: Path, name: str) -> dict[str, Any] | None:
    """The file's object, or ``None`` when it is missing, torn or not an object."""
    try:
        doc = json.loads((state / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("at"), (int, float)) else None


def _alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True  # the process exists, another user's
    except (OSError, ValueError, TypeError):
        return False
    return True


def view(state: Path, name: str, now: float | None = None) -> dict[str, Any]:
    """What a reader may say about the program that keeps ``name``.

    ``configured`` is false when it never wrote one here. Otherwise ``running``, ``seen_s_ago``
    (grows while the program is not running), ``why_not`` when it is not, and the program's own
    fields as last written (``fields``): for a program that is not running these are the last
    seen values, never current ones."""
    doc = read(state, name)
    if doc is None:
        return {"configured": False, "running": False}
    clock = time.time() if now is None else now
    seen = max(0.0, clock - float(doc["at"]))
    window = doc.get("stale_after")
    limit = float(window) if isinstance(window, (int, float)) and window > 0 else STALE_AFTER
    if doc.get("stopped") is True:
        why = "stopped"
    elif not _alive(doc.get("pid")):
        why = "its process is gone"
    elif seen > limit:
        why = f"no sign of life for {round(seen)} s"
    else:
        why = _not_responding(doc, clock)
    quiet = _quiet(doc, clock)
    skip = {"at", "pid", "stale_after", "stopped", "progress_at", "progress_within"}
    return {
        "configured": True,
        "running": not why,
        "why_not": why,
        "seen_s_ago": round(seen, 1),
        #: How old the fields are: since the loop's last progress when it stamps one, else since
        #: the last write. For a program that is not running they are old, never current.
        "values_s_ago": round(seen if quiet is None else max(seen, quiet), 1),
        "fields": {k: v for k, v in doc.items() if k not in skip},
    }


def _quiet(doc: dict[str, Any], clock: float) -> float | None:
    """Seconds since the loop last stamped progress; ``None`` when it never stamped any."""
    at = doc.get("progress_at")
    return max(0.0, clock - float(at)) if isinstance(at, (int, float)) else None


def _not_responding(doc: dict[str, Any], clock: float) -> str:
    """Why a program whose file is fresh is still not running: its loop made no progress for
    longer than the bound it stated plus :data:`PROGRESS_MARGIN`; ``""`` otherwise."""
    quiet, within = _quiet(doc, clock), doc.get("progress_within")
    if quiet is None or not isinstance(within, (int, float)):
        return ""
    if quiet > float(within) + PROGRESS_MARGIN:
        return f"not responding since {round(quiet)} seconds"
    return ""
