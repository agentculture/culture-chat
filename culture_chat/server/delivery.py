"""Which stored events a client session is sent (protocol "The client protocol").

A subscription names rooms, or none for "every room the participant has
joined". Membership is read at the moment of each event, from the store's
in-memory map, so a later join takes effect at once and a participant that
leaves or is removed receives the ``member.leave`` that names it and no event of
that room after it, even from a subscription that named the room.
On top of the rooms, a participant always receives:

- an event it sent, and a ``member.leave`` that names it;
- a ``message.post`` that mentions it, whatever room it is in (mention delivery);
- a ``presence.update`` about itself or about a participant it shares a room with now
  (among the rooms the subscription follows).

``node.start`` belongs to no room and is not sent to clients. A type this
version does not know (a later 1.x) is stored but never delivered.

For a person's session, an event of a room is sent only while the person holds a grant for
the room in the node's copy of the registry (``may_see``, read at each event, so a revoked
grant stops delivery with the next refresh of the copy). The other paths above (the person's
own events, mentions, presence) do not consult the grants yet; the rule for every path and
every event type is the next task's (t6).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from culture_chat.protocol.contract import EVENT_TYPES
from culture_chat.store import Store

DELIVERED_TYPES = frozenset(EVENT_TYPES) - {"node.start"}

#: Whether the session may be sent an event of this room now (a person's grants).
MaySee = Callable[[str | None], bool]


class Subscription:
    def __init__(
        self,
        store: Store,
        participant: dict[str, Any],
        rooms: list[str] | None,
        may_see: MaySee | None = None,
    ):
        self.store = store
        self.participant = participant
        self.rooms = set(rooms) if rooms else None
        self.may_see = may_see

    def _rooms(self) -> set[str]:
        """The rooms this session follows now: the named ones it is still a member of."""
        current = self.store.rooms_of(self.participant)
        return current if self.rooms is None else current & self.rooms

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
        if self.rooms is not None and room not in self.rooms:
            return False
        if self.may_see is not None and not self.may_see(room):
            return False
        return self.store.is_member(room, me)
