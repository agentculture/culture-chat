"""The node's state file for ``status`` and ``doctor``: how old its copy of people and grants is.

Once a second, on the loop, :func:`report_registry` writes what `registry_report` says (a
few numbers and the last read's failure; nothing about a person) to ``registry-status.json``. The
write is a few hundred bytes. A node whose loop is blocked stops writing, and a reader then counts
it as not running (``culture_chat.observe.files``).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from culture_chat.observe.files import BEAT, Reporter
from culture_chat.server.registry import Registry


def registry_report(registry: Registry) -> dict[str, Any]:
    """What the node tells ``status`` and ``doctor`` (``culture_chat.observe``): when the last
    successful read started (wall clock, so its age grows while the node is down), why the last
    read failed while it does, and whether the copy is expired. No person's data."""
    age = registry.age()
    return {
        "last_ok_at": None if age is None else time.time() - age,
        "failing": None if registry.failing is None else registry.failing[:200],
        "expired": registry.expired,
        "max_stale_s": registry.max_stale,
    }


async def report_registry(registry: Registry, reporter: Reporter) -> None:
    """Write the registry's report every :data:`BEAT` seconds until cancelled."""
    while True:
        reporter.put(registry_report(registry), force=True)
        await asyncio.sleep(BEAT)
