"""One read of the registry as the node holds it: :class:`Snapshot` (``registry.py`` keeps it).

Standard library only. A row is ``(email, state, room or None, level or None)``; a row whose
email is not lowercase is skipped, never merged with another (migration 0004 refuses such a
row; a database that still holds one is reported by the registry once), and two rows that name
one person with different states give that person the more restrictive state.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: A grant's levels: ``read`` sees a room and sends nothing into it; ``write`` also sends.
READ, WRITE = "read", "write"

#: The states of a person, least restrictive first; a state not listed is the most restrictive.
STATES = ("approved", "invited", "removed", "deleted", "banned")

#: (email, state, room or None, level or None); a row of three, as the first release read them,
#: is a grant at ``write``.
Row = tuple[Any, ...]
Level = str


@dataclass(frozen=True)
class Snapshot:
    """People by lowercase email (their state) and, for each, the level of each room's grant.

    ``refused`` holds the emails of rows skipped because they are not lowercase."""

    people: Mapping[str, str] = field(default_factory=dict)
    grants: Mapping[str, Mapping[str, Level]] = field(default_factory=dict)
    refused: frozenset[str] = frozenset()

    @classmethod
    def of(cls, rows: Iterable[Row]) -> Snapshot:
        people: dict[str, str] = {}
        grants: dict[str, dict[str, Level]] = {}
        refused: set[str] = set()
        for email, state, room, *rest in rows:
            if email != email.lower():  # never merged with the lowercase row of another
                refused.add(email)
                continue
            people[email] = _stricter(people.get(email), state)
            if room is not None:
                grants.setdefault(email, {})[room] = _level(rest[0] if rest else WRITE)
        return cls(people, grants, frozenset(refused))


def _rank(state: str) -> int:
    return STATES.index(state) if state in STATES else len(STATES)


def _stricter(held: str | None, state: str) -> str:
    """Of two states read for one person, the more restrictive."""
    return state if held is None or _rank(state) > _rank(held) else held


def _level(text: str | None) -> Level:
    """``write`` only when the row says so; anything else the schema would refuse is read."""
    return WRITE if text == WRITE else READ
