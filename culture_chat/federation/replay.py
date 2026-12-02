"""A room replayed to a node added to its scope later (design record Decision 7).

The sending side (``link.py``): when a neighbour streams a ``room.scope`` that adds the peer
to a room, and the peer has not been sent the room's ``room.create`` on this connection, it
sends ``resync`` with reason ``scope_added`` and replays the room's events from its log, the
creation first, up to and including that ``room.scope``, then carries on. When its ordinary
pass reaches such a creation first, it sends ``resync`` ``scope_added`` just before it.

The receiving side, here. A ``resync`` ``scope_added`` opens a pass for one room: the room
whose ``room.create`` is the next event on that connection (``Link.opened``). The pass for that
room ends when the room is admitted (this node holds it and is inside its scope) or when the
connection ends. While it is open, the receiver keeps aside, unstored and undelivered
(:func:`keepable`, ``Store.hold``), what it would otherwise refuse only because it did not
hold the room yet: the room's ``room.create`` whose scope leaves this node out (while
including its home node), an event of the room while its creation is kept aside, and an
event of the room while this node holds it but is outside its scope. Bounds: at most
:data:`MAX_HELD` kept events in all, at most an equal share of that per trusted node for the
events one neighbour relayed (:func:`neighbour_cap`), and a kept event not admitted within
:data:`KEEP_FOR_MS` is dropped (``Mesh``, at start and every minute); a dropped event is
replayed again by the next ``scope_added`` pass, since a neighbour replays the whole room.

When a ``room.scope`` arrives, :func:`admit` checks whether the room's home node, from the
room's owner, now admits this node: the latest scope in display order among the creation and
every such ``room.scope`` must include it. If so, it stores the creation and those
``room.scope`` events, then judges every other kept event in display order with the ordinary
checks: the origin by the scope at the event's place, and for ``run.notice`` and
``room.compaction`` the sender's membership at the event's place (its latest ``member.join``
or ``member.leave`` held before it), so a ``member.join`` before the ``run.notice`` that needs
it counts and a later ``member.leave`` does not. Every event is still the original, signed by
its origin; nothing is re-signed. Admission reads the kept events a page at a time and gives
the event loop back every :data:`ADMIT_BATCH` events or :data:`ADMIT_SLICE` seconds, whichever
comes first, so a large room does not silence the node's links.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Collection
from typing import Any

from culture_chat.federation import checks
from culture_chat.federation.checks import in_scope
from culture_chat.federation.trust import TrustList
from culture_chat.protocol.contract import ROOM_CREATE, ROOM_SCOPE
from culture_chat.server.node import Node
from culture_chat.store import Store, order_key, parse_id

#: Kept events across every room; past this, a replayed event is refused as before.
MAX_HELD = 100_000
#: A kept event not admitted within this age is dropped (24 hours).
KEEP_FOR_MS = 24 * 3600 * 1000
#: Admission gives the event loop back after this many kept events judged ...
ADMIT_BATCH = 100
#: ... or after this many seconds, whichever comes first.
ADMIT_SLICE = 0.05

#: Called for a kept event refused when it is judged: (neighbour, code, event, detail).
OnRefused = Callable[[str, str, dict[str, Any], str], None]


def neighbour_cap(trust: TrustList) -> int:
    """What one neighbour's relayed events may take of :data:`MAX_HELD`: an equal share per
    node in the trust list, so the others always have room for theirs."""
    return MAX_HELD // max(1, len(trust.names()))


def keepable(
    store: Store,
    event: Any,
    refused: checks.Refused,
    opened: Collection[str],
    via: str,
    cap: int = MAX_HELD,
) -> str | None:
    """The room to keep a refused, replayed event aside for, or ``None`` to refuse it.

    ``opened`` holds the rooms whose pass is open on the connection, ``via`` is the relaying
    neighbour and ``cap`` what it may keep. Each read here is one indexed lookup or a count
    held in memory, so the cost does not grow with the number kept.
    """
    if not isinstance(event, dict):
        return None
    if store.held_count() >= MAX_HELD or store.held_count(via) >= cap:
        return None
    room = None
    if isinstance(refused, checks.Outside):
        room = event["id"] if event.get("type") == ROOM_CREATE else event.get("room")
    elif isinstance(refused, checks.NoRoom) and isinstance(event.get("room"), str):
        room = event["room"] if store.holds_create(event["room"]) else None
    return room if room in opened else None


async def admit(node: Node, room: str, trust: TrustList, on_refused: OnRefused) -> list[str]:
    """Judge the events kept for ``room`` if a ``room.scope`` now admits this node.

    Returns the ids stored. Nothing happens while nothing admits this node: the kept events
    stay aside, unstored. Only the events judged are removed, so one kept while this runs
    stays for the next admission.
    """
    store, me = node.store, node.name
    if not store.holds_any(room):
        return []
    create = _creation(store, room)
    if create is None:
        return []
    home, owner = parse_id(create[0]["id"]).node, create[0]["sender"]
    scopes = [
        (ev, via)
        for ev, via in store.held_scopes(room)
        if parse_id(ev["id"]).node == home
        and ev.get("sender") == owner
        and _signed(ev, store, trust, node)
    ]
    latest = _latest_scope(store, room, create[0], [ev for ev, _ in scopes])
    if not in_scope(latest, me, trust, me):
        return []
    stored: list[str] = []
    first = sorted([create, *scopes], key=lambda pair: order_key(pair[0]))
    for ev, via in first:  # the creation and the scopes that admit this node, first
        if via is None:
            continue  # the creation is already in the log
        if not _signed(ev, store, trust, node) or not in_scope(latest, via, trust, me):
            on_refused(via, "out_of_scope", ev, "the relaying neighbour is outside the scope")
        elif node.commit(ev).status == "stored":
            stored.append(ev["id"])
    store.drop_held_ids(ev["id"] for ev, via in first if via is not None)
    stored += await _judge_rest(node, room, trust, on_refused)
    return stored


async def _judge_rest(node: Node, room: str, trust: TrustList, on_refused: OnRefused) -> list[str]:
    """Every other kept event of ``room`` in display order, a page at a time, yielding."""
    stored: list[str] = []
    after, done, since = "", 0, time.monotonic()
    while page := node.store.held_page(room, after):
        judged: list[str] = []
        for okey, ev, via in page:
            stored += _judge(node, ev, via, trust, on_refused)
            judged.append(ev["id"])
            after, done = okey, done + 1
            if done % ADMIT_BATCH == 0 or time.monotonic() - since > ADMIT_SLICE:
                node.store.drop_held_ids(judged)
                judged = []
                await asyncio.sleep(0)
                since = time.monotonic()
        node.store.drop_held_ids(judged)
    return stored


def adds(event: dict[str, Any], peer: str, store: Store, trust: TrustList, me: str) -> bool:
    """Whether a stored event is a ``room.scope`` that adds ``peer`` to its room: the peer is
    inside the scope it sets and was outside the scope before it in display order."""
    if event.get("type") != ROOM_SCOPE or not isinstance(event.get("room"), str):
        return False
    before = store.scope_at(event["room"], order_key(event))
    sets = event.get("data", {}).get("scope")
    return in_scope(sets, peer, trust, me) and not in_scope(before, peer, trust, me)


def leaves_out(event: dict[str, Any], peer: str, trust: TrustList, me: str) -> bool:
    """Whether an event is a ``room.create`` whose own scope leaves ``peer`` out: sent to the
    peer only because a later ``room.scope`` added it."""
    if event.get("type") != ROOM_CREATE:
        return False
    return not in_scope(event.get("data", {}).get("scope"), peer, trust, me)


def _creation(store: Store, room: str) -> tuple[dict[str, Any], str | None] | None:
    """The room's ``room.create``: kept (with the neighbour it came from), else stored
    (with ``None``), else ``None``."""
    kept = store.held_event(room)
    if kept is not None and kept[0].get("type") == ROOM_CREATE:
        return kept
    stored = store.get(room)
    return (stored.event, None) if stored is not None else None


def _latest_scope(store: Store, room: str, create: dict, scopes: list[dict]) -> Any:
    """The latest scope in display order among the creation, the latest ``room.scope`` the
    log holds for the room and the kept ones from its home node."""
    held = store.last_scope(room)
    found = [create, *([held] if held is not None else []), *scopes]
    latest = max(found, key=order_key)
    return latest["data"].get("scope")


def _signed(event: dict[str, Any], store: Store, trust: TrustList, node: Node) -> bool:
    """The envelope checks again (the trust list may have changed while it was kept)."""
    try:
        checks.check_signed(event, store, trust, node.name, node.key)
    except checks.Refused:
        return False
    return True


def _judge(
    node: Node, event: dict[str, Any], via: str, trust: TrustList, on_refused: OnRefused
) -> list[str]:
    try:
        verdict = checks.check(event, node.store, trust, node.name, node.key, via=via)
    except checks.Refused as refused:
        on_refused(via, refused.code, event, refused.detail)
        if refused.code == "conflict":
            node.commit(event)  # keeps the first; the store audits it
        return []
    if verdict == checks.DUPLICATE:
        return []
    node.commit(event)
    return [event["id"]]
