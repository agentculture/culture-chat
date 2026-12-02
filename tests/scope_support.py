"""A node, thor, that judges events replayed to it by its neighbours odin and loki.

In process, on one store, with no link: :func:`offer` does what a link's reader does with one
event of a ``scope_added`` pass (store, keep aside or refuse), :func:`admit` runs admission.
Used by ``tests/test_scope_replay_units.py`` and the tests beside it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from culture_chat.federation import checks, replay
from culture_chat.server.keys import NodeKey
from culture_chat.server.node import Node
from culture_chat.store import Store
from tests.store_support import EPOCH_A
from tests.test_federation_new_types import Trust as _Trust
from tests.test_federation_new_types import agent

__all__ = ["RUN_ID", "T0", "Origin", "Trust", "admit", "agent", "listed", "new_world", "offer"]

RUN_ID = "odin-bridge.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"
T0 = 1_800_000_000_000


class Trust(_Trust):
    """The trust list's keys, and the names in it."""

    def names(self) -> list[str]:
        return sorted(self.keys)


class Origin:
    """A node that signs events with its own key, at a wall clock the test chooses."""

    def __init__(self, name: str, folder: Path):
        self.name, self.key, self.seq = name, NodeKey.load_or_create(folder / f"{name}.key"), 1

    def event(self, etype, sender, data, room=None, *, at: int) -> dict:
        self.seq += 1
        ev = {"v": 1, "id": f"{self.name}.{EPOCH_A}.{self.seq}", "type": etype, "data": data}
        ev.update(hlc={"wall_ms": T0 + at, "logical": 0}, sender=sender)
        if room is not None:
            ev["room"] = room
        ev["sig"] = self.key.sign(ev)
        return ev


def listed(*nodes: str) -> dict:
    return {"mode": "listed", "nodes": list(nodes)}


def new_world(folder: Path, now: Callable[[], int] | None = None) -> dict:
    """thor's store, node and key, odin and loki as origins, and the rooms of an open pass."""
    odin, loki = Origin("odin", folder), Origin("loki", folder)
    own = NodeKey.load_or_create(folder / "thor.key")
    store = Store(folder / "thor.db", "thor", **({"now": now} if now else {}))
    w = {"store": store, "odin": odin, "loki": loki, "own": own, "path": folder / "thor.db"}
    w["opened"] = set()  # the rooms whose scope_added pass is open on the link
    w["trust"] = Trust({"odin": odin.key, "loki": loki.key})
    w["node"] = Node("thor", store, own)
    return w


def offer(w, event, via="loki") -> str:
    """What thor does with an event in a ``scope_added`` replay: store, keep or refuse.

    A ``room.create`` offered here opens the pass for its room, as the creation that follows a
    ``resync`` ``scope_added`` does on a link.
    """
    if event.get("type") == "room.create":
        w["opened"].add(event["id"])
    try:
        verdict = checks.check(event, w["store"], w["trust"], "thor", w["own"], via=via)
    except checks.Refused as refused:
        room = replay.keepable(w["store"], event, refused, w["opened"], via)
        if room is None:
            return refused.code
        w["store"].hold(event, room, via)
        return "kept"
    if verdict is None:
        w["node"].commit(event)
    return verdict or "stored"


def admit(w, room: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Admission of ``room``'s kept events: (the ids it stored, (id, code) of those refused)."""
    refused: list[tuple[str, str]] = []

    def on_refused(via: str, code: str, event: dict, detail: str) -> None:
        refused.append((event["id"], code))

    stored = asyncio.run(replay.admit(w["node"], room, w["trust"], on_refused))
    return stored, refused
