"""Which stored events a client session is sent (protocol "The client protocol").

A subscription names rooms, or none for "every room the participant has
joined", read at the moment of each event so a later join takes effect at once.
On top of the rooms, a participant always receives:

- an event it sent, and a ``member.leave`` that names it;
- a ``message.post`` that mentions it, whatever room it is in (mention delivery);
- a ``presence.update`` about itself or about a participant it shares a room with.

``node.start`` belongs to no room and is not sent to clients. A type this
version does not know (a later 1.x) is stored but never delivered.
"""

from __future__ import annotations

from typing import Any

from culture_chat.protocol.contract import EVENT_TYPES
from culture_chat.store import Store

DELIVERED_TYPES = frozenset(EVENT_TYPES) - {"node.start"}


class Subscription:
    def __init__(self, store: Store, participant: dict[str, Any], rooms: list[str] | None):
        self.store = store
        self.participant = participant
        self.rooms = set(rooms) if rooms else None

    def _rooms(self) -> set[str]:
        return self.rooms if self.rooms is not None else self.store.rooms_of(self.participant)

    def wants(self, event: dict[str, Any]) -> bool:
        etype, data, me = event.get("type"), event.get("data") or {}, self.participant
        if etype not in DELIVERED_TYPES:
            return False
        if event.get("sender") == me:
            return True
        if etype == "message.post" and me in data.get("mentions", []):
            return True
        if etype == "member.leave" and data.get("participant") == me:
            return True
        if etype == "presence.update":
            who = data.get("participant")
            return who == me or bool(self._rooms() & self.store.rooms_of(who))
        room = event["id"] if etype == "room.create" else event.get("room")
        if self.rooms is not None:
            return room in self.rooms
        return self.store.is_member(room, me)
