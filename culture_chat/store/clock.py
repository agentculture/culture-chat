"""The hybrid logical clock rules of the protocol ("Display order of a room")."""

from __future__ import annotations

SKEW_LIMIT_MS = 60_000


def tick(clock: tuple[int, int], now_ms: int) -> tuple[int, int]:
    """The reading for an event this node creates at physical time ``now_ms``.

    A reading far ahead is adopted as it is (protocol "Display order", stated limits).
    """
    if now_ms > clock[0]:
        return (now_ms, 0)
    return (clock[0], clock[1] + 1)


def merge(
    clock: tuple[int, int], seen: tuple[int, int], now_ms: int
) -> tuple[tuple[int, int], bool]:
    """The clock after storing an event read ``seen``; the flag is true for clock skew.

    An event more than 60 s ahead of the physical time ``now_ms`` is stored and
    shown at its own place, but the clock does not follow it.
    """
    if seen[0] > now_ms + SKEW_LIMIT_MS:
        return clock, True
    return max(clock, seen), False
