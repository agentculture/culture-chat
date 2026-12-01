"""The count and the audit line for every event refused from a peer, and the links status file.

Protocol "Containment belongs to the room": every event a node refuses for any
reason is counted and written to an audit line. The audit is
``refusals.jsonl`` in the state directory, one JSON object per refusal, each
written and fsynced before the ``refuse`` frame goes out; the counts by code
are kept from it (counted at start, one line at a time; the file is never
truncated, so the count at start takes longer as it grows) and in ``links-status.json``, which the
node rewrites when a link changes and ``culture-chat links status`` reads.
"""

from __future__ import annotations

import collections
import json
import os
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

AUDIT_FILE = "refusals.jsonl"
STATUS_FILE = "links-status.json"


def iter_audit(state: Path) -> Iterator[dict[str, Any]]:
    """The audit lines one at a time, so the whole file is never held in memory."""
    try:
        handle = open(state / AUDIT_FILE, encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for line in handle:
            try:
                parsed = json.loads(line)
            except ValueError:
                continue  # a line torn by a crash mid-write; the rest still count
            if isinstance(parsed, dict):
                yield parsed


def read_audit(state: Path) -> list[dict[str, Any]]:
    return list(iter_audit(state))


def counts(lines: Iterable[dict[str, Any]]) -> dict[str, int]:
    return dict(sorted(collections.Counter(str(r.get("code")) for r in lines).items()))


class Audit:
    def __init__(self, state: Path):
        self.state = state
        self.refused: collections.Counter[str] = collections.Counter(counts(iter_audit(state)))
        self.skewed = 0

    def refusal(self, peer: str, code: str, event: Any, detail: str) -> None:
        event_id = event.get("id") if isinstance(event, dict) else None
        line: dict[str, Any] = {"ms": int(time.time() * 1000), "peer": peer, "code": code}
        if isinstance(event_id, str):
            line["id"] = event_id[:200]
            line["origin"] = event_id.split(".", 1)[0][:32]
        if detail:
            line["detail"] = detail[:300]
        fd = os.open(self.state / AUDIT_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.refused[code] += 1


def write_status(state: Path, status: dict[str, Any]) -> None:
    path = state / STATUS_FILE
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(status, sort_keys=True, indent=1) + "\n")
    os.replace(tmp, path)


def read_status(state: Path) -> dict[str, Any] | None:
    try:
        return json.loads((state / STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
