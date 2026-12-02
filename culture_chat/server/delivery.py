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

For a person, a personal agent or a guest every one of these paths is limited by the
session's :class:`~culture_chat.server.access.Reach`, read at each event and at each replayed
event: nothing of a room it may not reach now is sent, not its own events there, not a
mention, not the ``member.leave`` that names it, not presence that would show the room, and
not history on a subscribe or replay after a grant is removed. A personal agent is not sent a
post that mentions it from anyone but its person (``docs/protocol/client-v2.md``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from culture_chat.protocol.contract import EVENT_TYPES
from culture_chat.store import Store
from culture_chat.store.projection import pkey

if TYPE_CHECKING:
    from culture_chat.server.access import Reach

DELIVERED_TYPES = frozenset(EVENT_TYPES) - {"node.start"}


class Subscription:
    def __init__(
        self,
        store: Store,
        participant: dict[str, Any],
        rooms: list[str] | None,
        reach: Reach | None = None,
    ):
        self.store = store
        self.participant = participant
        self.rooms = set(rooms) if rooms else None
        self.reach = reach
        self._me = pkey(participant)

    def _rooms(self) -> set[str]:
        """The rooms this session follows now: the named ones it is still a member of and,
        for a limited session, may still reach."""
        if self.reach is not None and self.reach.reader:
            return {room for room in self.rooms or () if self.reach.room_ok(room)}
        current = self.store.rooms_of(self.participant)
        if self.reach is not None:
            current = {room for room in current if self.reach.room_ok(room)}
        return current if self.rooms is None else current & self.rooms

    def following(self) -> set[str]:
        """The rooms this session follows now (:meth:`_rooms`)."""
        return self._rooms()

    def sees_presence(self, key: str, mine: set[str] | None = None) -> bool:
        """Whether the presence of the participant with this key (``pkey``) is shown: its own,
        or a participant that shares a room with this one among the rooms it follows now.

        ``mine`` is :meth:`_rooms` when the caller already has it (one read for many keys).
        The ``presence`` query uses this same method, so it shows what delivery shows.
        """
        if key == self._me:
            return True
        mine = self._rooms() if mine is None else mine
        return bool(mine & self.store.rooms_of_key(key))

    def wants(self, event: dict[str, Any]) -> bool:
        etype, data, me = event.get("type"), event.get("data") or {}, self.participant
        if etype not in DELIVERED_TYPES:
            return False
        if self.reach is not None and self.reach.reader:
            return self._reader_wants(event)
        if etype == "presence.update":
            return self.sees_presence(pkey(data.get("participant")))
        room = event["id"] if etype == "room.create" else event.get("room")
        reach = self.reach
        if reach is not None and not (reach.room_ok(room) and reach.takes(event, me)):
            return False
        if self._about_me(event, etype, data):
            return True
        if self.rooms is not None and room not in self.rooms:
            return False
        return self.store.is_member(room, me)

    def _about_me(self, event: dict[str, Any], etype: Any, data: dict[str, Any]) -> bool:
        """The participant's own event, a mention of them, or their removal from a room."""
        me = self.participant
        if event.get("sender") == me:
            return True
        if etype == "message.post" and me in data.get("mentions", []):
            return True
        return etype == "member.leave" and data.get("participant") == me

    def _reader_wants(self, event: dict[str, Any]) -> bool:
        """A reader (the embed account) is sent the events of the rooms it named that its reach
        allows now, member or not, and no presence."""
        etype = event.get("type")
        room = event["id"] if etype == "room.create" else event.get("room")
        return etype != "presence.update" and room in self._rooms()
