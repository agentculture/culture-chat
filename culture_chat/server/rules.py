"""The origin's checks on an event a local participant asks for (protocol "Event types").

These run where an event is *created*, before an id is drawn. They read only
the store's current state, never the network, so the link task can reuse the
store-and-deliver step (:meth:`Node.commit`) without these origin-only checks.
Each refusal carries a client error code from ``contract/client.json``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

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
    if etype in ("room.update", "room.scope"):
        _owner_at_home(node, room, sender)
        if etype == "room.scope":
            _scope_has_home(data["scope"], room["home"])
    elif etype == "member.leave":
        if data["participant"] != sender and room["owner"] != sender:
            raise Refusal("not_permitted", "only the participant or the room's owner removes it")
    elif etype == "message.post":
        _check_post(store, room, sender, data, is_bridge)
    elif etype == "thread.close":
        root = _message_in(store, data["thread"], room["id"], "thread")
        if root["sender"] != sender and room["owner"] != sender:
            raise Refusal("not_permitted", "only the root's sender or the room's owner closes it")


def _check_create(store: Store, node: str, data: dict[str, Any]) -> None:
    _scope_has_home(data["scope"], node)
    if store.room_by_name(data["name"]) is not None:
        raise Refusal("invalid", f"this node already holds a room named {data['name']}")


def _check_post(
    store: Store,
    room: dict[str, Any],
    sender: dict[str, Any],
    data: dict[str, Any],
    is_bridge: Callable[[], bool],
) -> None:
    if "run" in data and not is_bridge():
        raise Refusal("not_permitted", "only a bridge identity of this node may post run output")
    if not store.is_member(room["id"], sender):
        raise Refusal("not_member", "join the room before posting")
    if "reply_to" in data:
        _message_in(store, data["reply_to"], room["id"], "reply_to")
    if "thread" in data:
        _message_in(store, data["thread"], room["id"], "thread")
        thread = store.thread(data["thread"])
        if thread and thread.get("closed_event"):
            raise Refusal("thread_closed", "the thread is closed")
