"""A room replayed to a node added to its scope later (design record Decision 7).

The sending side (``link.py``): when a neighbour streams a ``room.scope`` that adds the peer
to a room, and the peer has not been sent the room's ``room.create`` on this connection, it
sends ``resync`` with reason ``scope_added`` and replays the room's events from its log, the
creation first, up to and including that ``room.scope``, then carries on.

The receiving side, here. During a ``scope_added`` pass it keeps aside, unstored and
undelivered (:func:`keepable`, ``Store.hold``), what it would otherwise refuse only because it
did not hold the room yet: a ``room.create`` whose scope leaves this node out (while including
its home node), an event of a room whose creation is kept aside, and an event of a room it
holds while it is outside that room's scope. When a ``room.scope`` arrives,
:func:`admit` checks whether the room's home node, from the room's owner, now admits this
node: the latest scope in display order among the creation and every such ``room.scope``
must include it. If so, it stores the creation and those ``room.scope`` events, then judges
every other kept event in display order with the ordinary checks: the origin by the scope at
the event's place, membership as it stands at that place (a ``member.join`` before the
``run.notice`` that needs it, a later ``member.leave`` after it). Every event is still the
original, signed by its origin; nothing is re-signed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from culture_chat.federation import checks
from culture_chat.federation.checks import in_scope
from culture_chat.federation.trust import TrustList
from culture_chat.protocol.contract import ROOM_CREATE, ROOM_SCOPE
from culture_chat.server.node import Node
from culture_chat.store import Store, order_key, parse_id

#: Kept events across every room; past this, a replayed event is refused as before.
MAX_HELD = 100_000

#: Called for a kept event refused when it is judged: (neighbour, code, event, detail).
OnRefused = Callable[[str, str, dict[str, Any], str], None]


def keepable(store: Store, event: Any, refused: checks.Refused) -> str | None:
    """The room to keep a refused, replayed event aside for, or ``None`` to refuse it."""
    if not isinstance(event, dict) or store.held_count() >= MAX_HELD:
        return None
    if isinstance(refused, checks.Outside):
        return event["id"] if event.get("type") == ROOM_CREATE else event.get("room")
    if isinstance(refused, checks.NoRoom) and isinstance(event.get("room"), str):
        held = store.held(event["room"])
        if any(ev.get("type") == ROOM_CREATE for ev, _ in held):
            return event["room"]
    return None


def admit(node: Node, room: str, trust: TrustList, on_refused: OnRefused) -> list[str]:
    """Judge the events kept for ``room`` if a ``room.scope`` now admits this node.

    Returns the ids stored. Nothing happens while nothing admits this node: the kept events
    stay aside, unstored.
    """
    store, me = node.store, node.name
    held = store.held(room)
    if not held:
        return []
    create = _creation(store, room, held)
    if create is None:
        return []
    home, owner = parse_id(create["id"]).node, create["sender"]
    scopes = [
        ev
        for ev, _ in held
        if ev.get("type") == ROOM_SCOPE
        and parse_id(ev["id"]).node == home
        and ev.get("sender") == owner
        and _signed(ev, store, trust, node)
    ]
    latest = _latest_scope(store, room, create, scopes)
    if not in_scope(latest, me, trust, me):
        return []
    first = {create["id"]} | {ev["id"] for ev in scopes}
    stored: list[str] = []
    for ev, via in held:  # the creation and the scopes that admit this node, first
        if ev["id"] not in first:
            continue
        if not _signed(ev, store, trust, node) or not in_scope(latest, via, trust, me):
            on_refused(via, "out_of_scope", ev, "the relaying neighbour is outside the scope")
        elif node.commit(ev).status == "stored":
            stored.append(ev["id"])
    for ev, via in held:  # then every other kept event, in display order
        if ev["id"] not in first:
            stored += _judge(node, ev, via, trust, on_refused)
    store.drop_held(room)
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


def _creation(store: Store, room: str, held: list[tuple[dict, str]]) -> dict[str, Any] | None:
    for ev, _ in held:
        if ev.get("type") == ROOM_CREATE and ev["id"] == room:
            return ev
    stored = store.get(room)
    return stored.event if stored is not None else None


def _latest_scope(store: Store, room: str, create: dict, scopes: list[dict]) -> Any:
    """The latest scope in display order among the creation, the ``room.scope`` events the
    log holds for the room and the kept ones from its home node."""
    found = [create, *store.room_events(room, types=[ROOM_SCOPE]), *scopes]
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
