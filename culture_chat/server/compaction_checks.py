"""The checks of a ``room.compaction``'s stretch, shared by the origin and a receiving node.

A compaction names the first and last message of its stretch (``first``, ``last``), and the
stretch is every message whose place in display order is from ``first`` to ``last``
(``culture_chat/compact/load.py``). So both must be messages of the room, ``first`` no later
than ``last``; for a room's compaction (no ``thread``) neither may be a thread reply, and for a
thread's, both are the thread's root or replies in it.

- The **home node** (the origin, ``server/rules.py``) holds every message it accepts a
  compaction for: a bound it does not hold is refused, and so is a stretch that overlaps a
  compaction of the room (or thread) it already holds, so two compact programs (two marked
  accounts) never write two compactions over the same messages: the second one is refused.
- A **receiving node** (``federation/checks.py``) may get the compaction before one of its
  messages: it checks only the bounds it holds, and never refuses a compaction for a bound it
  does not hold; the page and the context treat such a compaction as unresolved until both
  bounds arrive. It does not judge overlap (it may not hold every compaction yet).
"""

from __future__ import annotations

from typing import Any

from culture_chat.store import Store, order_key

COMPACTION = "room.compaction"
FIRST, LAST = "first", "last"


def _bound(store: Store, room: str, data: dict[str, Any], field: str) -> dict | None | str:
    """The bound's event, ``None`` when not held, or a problem's text."""
    held = store.get(data[field])
    if held is None:
        return None
    event = held.event
    if event.get("type") != "message.post" or event.get("room") != room:
        return f"{field} {data[field]} is not a message of this room"
    thread, its = data.get("thread"), (event.get("data") or {}).get("thread")
    if thread is None and its is not None:
        return f"{field} {data[field]} is a thread reply: a room's compaction covers its own"
    if thread is not None and event["id"] != thread and its != thread:
        return f"{field} {data[field]} is not a message of the thread {thread}"
    return event


def bounds_problem(store: Store, room: str, data: dict[str, Any], held: bool) -> str | None:
    """What is wrong with the stretch's bounds, or ``None``. ``held``: a bound this node does
    not hold is a problem (the home node), else it is not judged (a receiving node)."""
    found = {}
    for field in (FIRST, LAST):
        event = _bound(store, room, data, field)
        if isinstance(event, str):
            return event
        if event is None and held:
            return f"{field} {data[field]} is not a message of this room"
        found[field] = event
    first, last = found[FIRST], found[LAST]
    if first is not None and last is not None and order_key(first) > order_key(last):
        return "first comes after last in display order"
    return None


def overlap(store: Store, room: str, data: dict[str, Any]) -> str | None:
    """The id of a compaction of the room (or the same thread) this node holds whose stretch
    shares a place with this one's, or ``None``. Both bounds of ``data`` are held."""
    low = order_key(store.get(data[FIRST]).event)
    high = order_key(store.get(data[LAST]).event)
    for other in store.room_events(room, types=[COMPACTION]):
        theirs = other.get("data") or {}
        if theirs.get("thread") != data.get("thread"):
            continue
        first, last = store.get(theirs.get(FIRST, "")), store.get(theirs.get(LAST, ""))
        if first is None or last is None:
            continue
        if order_key(first.event) <= high and low <= order_key(last.event):
            return other["id"]
    return None
