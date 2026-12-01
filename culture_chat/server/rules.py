"""The origin's checks on an event a local participant asks for (protocol "Event types").

These run where an event is *created*, before an id is drawn. They read only
the store's current state, never the network, so the link task can reuse the
store-and-deliver step (:meth:`Node.commit`) without these origin-only checks.
Each refusal carries a client error code from ``contract/client.json``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from culture_chat.store import Store


class Refusal(Exception):
    """A refused request: ``code`` is a ``client.json`` error code, ``detail`` says why."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail[:300]


def _room(store: Store, room_id: str | None) -> dict[str, Any]:
    room = store.room(room_id) if room_id else None
    if room is None:
        raise Refusal("unknown_room", f"this node holds no room {room_id}")
    return room


def _scope_has_home(scope: dict[str, Any], home: str) -> None:
    if scope.get("mode") == "listed" and home not in scope.get("nodes", []):
        raise Refusal("invalid", f"a listed scope must include the room's home node {home}")


def _message_in(store: Store, event_id: str, room_id: str, what: str) -> dict[str, Any]:
    held = store.get(event_id)
    if held is None or held.event["type"] != "message.post" or held.event.get("room") != room_id:
        raise Refusal("invalid", f"{what} {event_id} is not a message of this room")
    return held.event


def _owner_at_home(node: str, room: dict[str, Any], sender: dict) -> None:
    if room["home"] != node:
        raise Refusal("not_permitted", f"only the room's home node {room['home']} may change it")
    if room["owner"] != sender:
        raise Refusal("not_permitted", "only the room's owner may change it")


def check(
    store: Store,
    node: str,
    sender: dict[str, Any],
    etype: str,
    room_id: str | None,
    data: dict[str, Any],
    is_bridge: Callable[[], bool] = lambda: False,
) -> None:
    """Raise :class:`Refusal` unless ``sender`` may create this event through this node.

    ``is_bridge`` says whether ``sender`` is a bridge identity of this node; it is called
    only for a post marked as run output, so a node reads its accounts only then.
    """
    if etype == "room.create":
        _check_create(store, node, data)
        return
    if etype == "presence.update":
        if data["participant"] != sender:
            raise Refusal("not_permitted", "a participant sets only its own presence")
        return
    room = _room(store, room_id)
    _in_scope(node, room)
    rule = _ROOM_RULES.get(etype)
    if rule is not None:
        rule(_Ask(store, node, sender, room, data, is_bridge))


class _Ask(NamedTuple):
    """One request for a room event, as the per-type rules read it."""

    store: Store
    node: str
    sender: dict[str, Any]
    room: dict[str, Any]
    data: dict[str, Any]
    is_bridge: Callable[[], bool]


def _in_scope(node: str, room: dict[str, Any]) -> None:
    """A node creates no event of a room whose scope does not include it (Containment)."""
    scope = room.get("scope") or {}
    if scope.get("mode") == "listed" and node not in scope.get("nodes", []):
        raise Refusal("not_permitted", f"this node {node} is outside the room's scope")


def _not_archived(room: dict[str, Any]) -> None:
    if room.get("archived") is True:
        raise Refusal("not_permitted", "the room is archived")


def _check_update(ask: _Ask) -> None:
    _owner_at_home(ask.node, ask.room, ask.sender)


def _check_scope(ask: _Ask) -> None:
    _owner_at_home(ask.node, ask.room, ask.sender)
    _scope_has_home(ask.data["scope"], ask.room["home"])


def _check_join(ask: _Ask) -> None:
    _not_archived(ask.room)


def _check_leave(ask: _Ask) -> None:
    if ask.data["participant"] != ask.sender and ask.room["owner"] != ask.sender:
        raise Refusal("not_permitted", "only the participant or the room's owner removes it")


def _check_close(ask: _Ask) -> None:
    root = _message_in(ask.store, ask.data["thread"], ask.room["id"], "thread")
    if root["sender"] != ask.sender and ask.room["owner"] != ask.sender:
        raise Refusal("not_permitted", "only the root's sender or the room's owner closes it")


def _check_create(store: Store, node: str, data: dict[str, Any]) -> None:
    _scope_has_home(data["scope"], node)
    if store.room_by_name(data["name"]) is not None:
        raise Refusal("invalid", f"this node already holds a room named {data['name']}")


def _check_post(ask: _Ask) -> None:
    store, room, data = ask.store, ask.room, ask.data
    if "run" in data and not ask.is_bridge():
        raise Refusal("not_permitted", "only a bridge identity of this node may post run output")
    _not_archived(room)
    if not store.is_member(room["id"], ask.sender):
        raise Refusal("not_member", "join the room before posting")
    if "reply_to" in data:
        _message_in(store, data["reply_to"], room["id"], "reply_to")
    if "thread" in data:
        _message_in(store, data["thread"], room["id"], "thread")
        thread = store.thread(data["thread"])
        if thread and thread.get("closed_event"):
            raise Refusal("thread_closed", "the thread is closed")


_ROOM_RULES: dict[str, Callable[[_Ask], None]] = {
    "room.update": _check_update,
    "room.scope": _check_scope,
    "member.join": _check_join,
    "member.leave": _check_leave,
    "message.post": _check_post,
    "thread.close": _check_close,
}
