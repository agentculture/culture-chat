"""What every node checks on an event from a neighbour, and which events it sends to one.

The receive checks run in the protocol's order ("The link protocol"), each with
its refusal code from ``contract/link.json``. They read only this node's store
and trust list. The forward rule is containment ("Containment belongs to the
room"): an event of a room goes only to a neighbour inside the room's scope.

Scopes (design record Decision 7): this node and the relaying neighbour are judged by the
room's scope as this node holds it now, and an event's origin by the scope at the event's
place in the room's display order (the latest ``room.scope`` before it, else the
``room.create``), so a room's history replayed late is judged as it was written. A
``room.scope`` is judged by the scope before it or the one it sets, so one that adds this
node back is accepted. Two refusals say an event may be kept aside for a replay
(:class:`Outside`, :class:`NoRoom`, ``federation/replay.py``).
"""

from __future__ import annotations

from typing import Any

from culture_chat.federation.trust import TrustList
from culture_chat.protocol.contract import EVENT_TYPES, canonical_problem, problems
from culture_chat.protocol.framing import MAX_SIGNING_INPUT
from culture_chat.server.compaction_checks import bounds_problem
from culture_chat.server.keys import NodeKey
from culture_chat.server.rules import EVENT_RULES
from culture_chat.store import Store, order_key, parse_id, signing_input

#: A duplicate: the same id with the same content. Dropped silently, never refused.
DUPLICATE = "duplicate"


class Refused(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail[:300]


class Outside(Refused):
    """``out_of_scope`` because this node is outside the room's scope as it holds it now."""


class NoRoom(Refused):
    """``unknown_room``: this node holds no ``room.create`` for the event's room."""


def in_scope(scope: dict[str, Any] | None, node: str, trust: TrustList, me: str) -> bool:
    """Whether ``node`` is inside a room scope as this node sees it.

    ``mesh`` is every node this node trusts (and this node itself).
    """
    if not isinstance(scope, dict):
        return False
    if scope.get("mode") == "mesh":
        return node == me or trust.key_of(node) is not None
    return node in scope.get("nodes", [])


def _sender_of_origin(sender: dict[str, Any], origin: str) -> bool:
    kind = sender.get("kind")
    if kind == "agent":
        return sender.get("id", "").split("-", 1)[0] == origin
    if kind == "node":
        return sender.get("node") == origin
    return kind == "person"  # vouched for by the origin node (protocol, part two planned)


def _key(node: str, me: str, own: NodeKey, trust: TrustList) -> str | None:
    return own.public_b64 if node == me else trust.key_of(node)


def check(
    event: Any, store: Store, trust: TrustList, me: str, own: NodeKey, *, via: str | None = None
) -> str | None:
    """``None`` to store the event, :data:`DUPLICATE` to drop it; raises :class:`Refused`.

    ``via`` is the neighbour that relayed the event: it must be inside the room's scope too.
    """
    verdict = check_signed(event, store, trust, me, own)
    if verdict is None:
        _room_rules(event, event["type"], (parse_id(event["id"]).node, via), store, trust, me)
    return verdict


def check_signed(event: Any, store: Store, trust: TrustList, me: str, own: NodeKey) -> str | None:
    """The checks before any room rule: shape, size, origin, signature, sender, id, schema."""
    if not isinstance(event, dict) or problems("envelope.json", event):
        wrong = problems("envelope.json", event)
        raise Refused("invalid", wrong[0] if wrong else "not an event")
    found = canonical_problem(event)
    if found:
        raise Refused("invalid", found)
    if len(signing_input(event)) > MAX_SIGNING_INPUT:
        raise Refused("too_large", "the event's signing input is over 64 KiB")
    origin = parse_id(event["id"]).node
    key = _key(origin, me, own, trust)
    if key is None:
        raise Refused("unknown_origin", f"{origin} is not in this node's trust list")
    if not NodeKey.verify(key, event):
        raise Refused("bad_signature", f"the signature is not {origin}'s")
    if not _sender_of_origin(event["sender"], origin):
        raise Refused("sender_not_of_origin", f"the sender does not belong to {origin}")
    seen = store.recognise(event)
    if seen == "same":
        return DUPLICATE
    if seen == "conflict":
        raise Refused("conflict", "another event is held under this id")
    etype = event["type"]
    if etype in EVENT_TYPES:
        wrong = problems("event.json", event)
        if wrong:
            raise Refused("invalid", wrong[0])
    return None


def _room_rules(
    event: dict[str, Any],
    etype: str,
    sources: tuple[str, str | None],
    store: Store,
    trust: TrustList,
    me: str,
) -> None:
    origin, via = sources
    if etype == "room.create":
        _create_scope_rules(event, origin, trust, me)
        _relay_rule(event["data"].get("scope"), via, trust, me)
        return
    room_id = event.get("room")
    if room_id is None:
        return
    room = store.room(room_id)
    if room is None:
        raise NoRoom("unknown_room", f"this node holds no room {room_id}")
    scope = room.get("scope")
    sets = event["data"].get("scope") if etype == "room.scope" else None
    if not (in_scope(scope, me, trust, me) or in_scope(sets, me, trust, me)):
        raise Outside("out_of_scope", f"{me} is outside the room's scope")
    if not in_scope(store.scope_at(room_id, order_key(event)), origin, trust, me):
        raise Refused("out_of_scope", f"the origin {origin} was outside the room's scope then")
    if not in_scope(sets, via, trust, me):
        _relay_rule(scope, via, trust, me)
    _authority_rules(event, etype, origin, room, store)


def _relay_rule(scope: Any, via: str | None, trust: TrustList, me: str) -> None:
    """A neighbour outside a room's scope must not hold the room's events, so none it relays."""
    if via is not None and not in_scope(scope, via, trust, me):
        raise Refused("out_of_scope", f"the relaying neighbour {via} is outside the room's scope")


def _create_scope_rules(event: dict[str, Any], origin: str, trust: TrustList, me: str) -> None:
    scope = event["data"].get("scope")
    if not in_scope(scope, origin, trust, me):
        raise Refused("out_of_scope", "a listed scope must include the room's home node")
    if not in_scope(scope, me, trust, me):
        raise Outside("out_of_scope", f"{me} is outside the room's scope")


def _authority_rules(
    event: dict[str, Any], etype: str, origin: str, room: dict[str, Any], store: Store
) -> None:
    """Who may change a room, from the room as this node holds it."""
    sender = event["sender"]
    if etype in ("room.update", "room.scope"):
        if origin != room["home"]:
            raise Refused("not_home", f"only the home node {room['home']} changes the room")
        if sender != room["owner"]:
            raise Refused("not_permitted", "only the room's owner changes the room")
    elif etype == "member.leave":
        if event["data"].get("participant") != sender and sender != room["owner"]:
            raise Refused("not_permitted", "only the participant or the owner removes it")
    rule = EVENT_RULES.get(etype)
    if rule is not None and rule.mark is not None:
        _marked_rules(event, etype, origin, room, store)


def _marked_rules(
    event: dict[str, Any], etype: str, origin: str, room: dict[str, Any], store: Store
) -> None:
    """A type only a marked account sends (``run.notice``, ``room.compaction``).

    This node cannot read the origin's accounts file, so it takes the mark (the bridge mark,
    the compactor mark) on the origin's word, as for run output, and checks nothing of it.
    It refuses what no origin could have created: a sender that is not an agent, a sender
    that was not a member of the room at the event's place in display order (its latest
    ``member.join`` or ``member.leave`` this node holds before the event is a join), a
    compaction away from the home node, or one whose bounds, of those this node holds, are not
    messages of the room (or are thread replies for a room's compaction) or are out of order.
    A bound this node does not hold is not judged: the message may come later
    (``server/compaction_checks.py``).
    """
    sender = event["sender"]
    if etype == "room.compaction":
        if origin != room["home"]:
            raise Refused("not_home", f"only the home node {room['home']} compacts the room")
        wrong = bounds_problem(store, room["id"], event["data"], held=False)
        if wrong:
            raise Refused("invalid", wrong)
    if sender.get("kind") != "agent":
        raise Refused("not_permitted", f"only an agent account sends {etype}")
    if not store.member_at(room["id"], sender, order_key(event)):
        raise Refused("not_permitted", f"the sender of {etype} was not a member of the room")


def wants(event: dict[str, Any], peer: str, store: Store, trust: TrustList, me: str) -> bool:
    """Whether this node sends a stored event to the neighbour ``peer`` (containment).

    Never to a peer the trust list does not hold, whatever the room's scope says.
    """
    if trust.key_of(peer) is None:
        return False
    etype = event.get("type")
    if etype == "room.create":
        room = store.room(event["id"])
        return room is not None and in_scope(room.get("scope"), peer, trust, me)
    room_id = event.get("room")
    if room_id is not None:
        room = store.room(room_id)
        return room is not None and in_scope(room.get("scope"), peer, trust, me)
    if etype == "presence.update":
        return _shares_a_room(event.get("data", {}).get("participant"), peer, store, trust, me)
    return True  # node.start, and a later type without a room


def _shares_a_room(who: Any, peer: str, store: Store, trust: TrustList, me: str) -> bool:
    """Whether a participant is in a room whose scope holds ``peer`` (for its presence)."""
    if not isinstance(who, dict):
        return False
    for rid in store.rooms_of(who):
        room = store.room(rid)
        if room is not None and in_scope(room.get("scope"), peer, trust, me):
            return True
    return False
