"""The run's W3C trace context on what the bridge posts, and finding those posts again.

Control API 4.0 gives every run ``trace.traceparent``: the trace id on every span
the core exports for the run, the id of the run's root span as the parent id, and
a sampled flag that says whether the core is exporting at the time of the read.
The bridge reads that value and never computes a trace id: how the core makes it
is not part of the contract. A post is a child of the run's root span: the run's
trace id and parent id, a span id of the bridge's own, and the flags as the core
gave them. A post whose run has no trace context carries none. The ``trace``
field is signed with the event and arrives at every node unchanged (protocol
"Trace context").
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")


def parse(traceparent: Any) -> tuple[str, str, str] | None:
    """(trace id, parent id, flags) of a version 00 ``traceparent``, else ``None``."""
    found = _TRACEPARENT.match(traceparent) if isinstance(traceparent, str) else None
    return found.groups() if found else None  # type: ignore[return-value]


def child(run_traceparent: Any, key: str) -> dict[str, str] | None:
    """The ``trace`` of a post for the run event or reply identified by ``key``.

    Same trace id, the run's id as the parent, a new span id of the bridge's own
    (the same for a repeated post of the same ``key``), the flags as given.
    ``None`` when the run has no usable trace context.
    """
    parts = parse(run_traceparent)
    if parts is None:
        return None
    trace_id, parent, flags = parts
    span = hashlib.sha256(f"bridge-span:{parent}:{key}".encode()).hexdigest()[:16]
    if span == "0" * 16:  # pragma: no cover - not a valid span id
        span = "0" * 15 + "1"
    return {"traceparent": f"00-{trace_id}-{span}-{flags}"}


def trace_id_in(event: dict[str, Any]) -> str | None:
    parts = parse((event.get("trace") or {}).get("traceparent", ""))
    return parts[0] if parts else None


def find_posts(events: Iterable[dict[str, Any]], trace_id: str) -> list[dict[str, Any]]:
    """The messages among ``events`` that carry ``trace_id`` (from a run's ``trace.traceparent``)."""
    return [
        e for e in events if e.get("type") == "message.post" and trace_id_in(e) == trace_id.lower()
    ]
