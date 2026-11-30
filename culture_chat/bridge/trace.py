"""The run's W3C trace context on what the bridge posts, and finding those posts again.

The control API carries no trace context for a run. The culture-agents core's
trace exporter (``core/src/trace/otlp.ts``, not part of its contract) derives a
run's trace id from its run id: the first 16 bytes of ``sha256("trace:" + run_id)``,
in hex. The bridge derives the same id, so the spans the core exports and the
chat messages the bridge posts share one trace. Each post gets its own span id
from the run id and the run event's cursor, so a repeated post carries the same
context. The ``trace`` field is signed with the event and arrives at every node
unchanged (protocol "Trace context").
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")


def _hex(text: str, size: int) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[: size * 2]


def trace_id_of(run_id: str) -> str:
    """The run's trace id, as the core's exporter computes it."""
    return _hex(f"trace:{run_id}", 16)


def context_for(run_id: str, key: int | str) -> dict[str, str]:
    """The ``trace`` of the bridge's post for the run event at cursor ``key`` (or a reply id)."""
    span = _hex(f"span:{run_id}:chat:{key}", 8)
    return {"traceparent": f"00-{trace_id_of(run_id)}-{span}-01"}


def trace_id_in(event: dict[str, Any]) -> str | None:
    found = _TRACEPARENT.match((event.get("trace") or {}).get("traceparent", ""))
    return found.group(1) if found else None


def find_posts(events: Iterable[dict[str, Any]], trace_id: str) -> list[dict[str, Any]]:
    """The messages among ``events`` that carry ``trace_id`` (a run's, from :func:`trace_id_of`)."""
    return [
        e for e in events if e.get("type") == "message.post" and trace_id_in(e) == trace_id.lower()
    ]
