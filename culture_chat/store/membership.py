"""Who is a member of which room, held in memory beside the ``members`` projection.

Delivery asks "is this participant in this room now?" for every event and every
session, so the store answers from memory rather than with a query each time.
The map holds participant keys (:func:`~culture_chat.store.projection.pkey`).
"""

from __future__ import annotations

from collections.abc import Iterable


class Membership:
    """Joined members by room, and the reverse index by participant."""

    def __init__(self, pairs: Iterable[tuple[str, str]] = ()):
        self._by_room: dict[str, set[str]] = {}
        self._by_participant: dict[str, set[str]] = {}
        for room, who in pairs:
            self._by_room.setdefault(room, set()).add(who)
            self._by_participant.setdefault(who, set()).add(room)

    def has(self, room: str, who: str) -> bool:
        return who in self._by_room.get(room, ())

    def rooms_of(self, who: str) -> frozenset[str]:
        return frozenset(self._by_participant.get(who, ()))

    def set_room(self, room: str, members: set[str]) -> None:
        """Replace one room's members with ``members`` (keys of participants)."""
        for who in self._by_room.pop(room, set()) - members:
            rooms = self._by_participant.get(who)
            if rooms is not None:
                rooms.discard(room)
                if not rooms:
                    del self._by_participant[who]
        if members:
            self._by_room[room] = set(members)
        for who in members:
            self._by_participant.setdefault(who, set()).add(room)
