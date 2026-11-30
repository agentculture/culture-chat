"""Builders for store tests: protocol events with placeholder signatures."""

from __future__ import annotations

import copy
from typing import Any

from tests.contract_support import validator_for

SIG = "ed25519:" + "A" * 86 + "=="
AGENT = {"kind": "agent", "id": "thor-culture-chat"}
OTHER = {"kind": "agent", "id": "thor-other"}
NODE_SENDER = {"kind": "node", "node": "thor"}
LISTED = {"mode": "listed", "nodes": ["thor", "atlas"]}
EPOCH_A = "01JDQ6X8Z5M3K7P9R2T4V6W8YA"
EPOCH_B = "01JDQ6X8Z5M3K7P9R2T4V6W8YB"

_VALIDATOR = None


def event(
    etype: str,
    seq: int,
    data: dict[str, Any],
    *,
    node: str = "thor",
    epoch: str = EPOCH_A,
    sender: dict[str, Any] | None = None,
    room: str | None = None,
    wall_ms: int = 1764504000000,
    logical: int = 0,
    check: bool = True,
) -> dict[str, Any]:
    """One event, validated against ``contract/event.json`` unless ``check`` is false."""
    global _VALIDATOR
    ev: dict[str, Any] = {
        "v": 1,
        "id": f"{node}.{epoch}.{seq}",
        "type": etype,
        "hlc": {"wall_ms": wall_ms, "logical": logical},
        "sender": sender or (NODE_SENDER if etype == "node.start" else AGENT),
        "data": data,
        "sig": SIG,
    }
    if room is not None:
        ev["room"] = room
    if check:
        _VALIDATOR = _VALIDATOR or validator_for("event.json")
        _VALIDATOR.validate(ev)
    return copy.deepcopy(ev)


def node_start(seq: int = 1, **kw: Any) -> dict[str, Any]:
    return event("node.start", seq, {"software": "culture-chat 0.0"}, **kw)


def room_create(seq: int, name: str = "general", scope: Any = None, **kw: Any) -> dict[str, Any]:
    return event("room.create", seq, {"name": name, "scope": scope or LISTED}, **kw)


def message(seq: int, room: str, text: str = "hello", **kw: Any) -> dict[str, Any]:
    data = {"text": text}
    if "thread" in kw:
        data["thread"] = kw.pop("thread")
    return event("message.post", seq, data, room=room, **kw)
