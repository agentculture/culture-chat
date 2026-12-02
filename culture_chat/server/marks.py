"""The marks of an account that name rooms: ``embed`` and ``compactor``.

Each is a list of room ids in the account's entry of ``accounts.json`` (local state, set by
``accounts embed`` and ``accounts compactor``): the rooms that program's account may read, and
for the compact program also the only rooms it may join and compact. Kept apart from
``accounts.py`` (the 400-line cap). Standard library only, like that module.

A mark that is there but malformed (a hand edit, or the boolean ``true`` an earlier build wrote
for ``compactor``) still marks the account and names no room: it fails closed, so the account
keeps the limits of its mark and reaches nothing.
"""

from __future__ import annotations

from typing import Any

#: The marks that name rooms, and what each is called in a message.
ROOM_MARKS = {"embed": "the embed program's", "compactor": "the compact program's account"}


def is_room_id(text: object) -> bool:
    from culture_chat.protocol.contract import is_valid

    return isinstance(text, str) and is_valid("common.json#/$defs/room_id", text)


def rooms_value(mark: str, rooms: list[str] | None) -> list[str] | None:
    """The value to write for ``mark``: the sorted, distinct room ids, or ``None`` to clear it.

    Raises ``ValueError`` for an empty list or anything that is not a room id."""
    if rooms is None:
        return None
    if not rooms or not all(is_room_id(room) for room in rooms):
        raise ValueError(f"the {mark} mark names one or more room ids (<node>.<epoch>.<seq>)")
    return sorted(set(rooms))


def rooms_of(entry: dict[str, Any], mark: str) -> frozenset[str] | None:
    """The rooms an entry's mark names; ``None`` without the mark (or on an imported entry);
    an empty set for a mark that is there but malformed."""
    if "imported" in entry or mark not in entry:
        return None
    rooms = entry[mark]
    if not isinstance(rooms, list) or not all(is_room_id(room) for room in rooms):
        return frozenset()
    return frozenset(rooms)


def listed(entry: dict[str, Any]) -> dict[str, Any]:
    """The room marks of an entry as ``accounts list`` shows them."""
    found: dict[str, Any] = {}
    for mark in ROOM_MARKS:
        rooms = rooms_of(entry, mark)
        if rooms is not None:
            found[mark] = sorted(rooms)
    return found
