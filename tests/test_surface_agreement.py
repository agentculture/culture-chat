"""One identity, the same attempts, three surfaces: the page, the Python client, a personal agent.

Spec claims c34 and c36, honesty condition h32. Ann holds a ``write`` grant for one room, a
``read`` grant for a second and none for a third; a fourth id names no room. The same attempts
(list rooms, join, read history, post, subscribe, list members, list threads, read presence, and
be sent a new message) are made through the web program's routes, through a person's session in
the Python client, and through an agent account owned by Ann. Each outcome is normalised to
allowed or refused, the refusal's code, and what was returned (names and texts, never ids), and
the three are compared item by item: 0 differences. Then a grant is revoked and each surface is
measured from the commit to the last new message it is still sent: under 1 second.
"""

from __future__ import annotations

import time

import pytest

from tests.agreement_support import (
    GHOST,
    HIDDEN,
    KEEP,
    LIVE_ROOMS,
    PAGE_CODE,
    PER_ROOM,
    READ,
    ROOMS,
    WRITE,
    Outcome,
    refused,
    world,
)
from tests.agreement_surfaces import NOT_OFFERED, SURFACES, Surface
from tests.person_support import ANN, revoke

LIMIT = 1.0  # seconds (spec c17, honesty h15; the node refreshes its copy every 0.25 s)
GIVE_UP = 10.0
DELIVERY = "delivery"
POST = "post"
HISTORY = "history"
WEB = "web"
NOT_PERMITTED = "not_permitted"
ROOMS_KEY = ("rooms", "")
PRESENCE_KEY = ("presence", "")
#: Every attempt whose refusal a surface can only show as a page (a status, not the node's
#: code), so its code is not compared: the named kinds, for the named surface, and nowhere else.
PAGE_ONLY = {
    (WEB, kind, room) for kind in (HISTORY, "members", "threads") for room in (HIDDEN, GHOST)
}


def collect(surface: Surface) -> dict[tuple[str, str], Outcome | None]:
    """Every attempt, in order, on one surface; ``None`` for one it has no way to make."""
    found: dict[tuple[str, str], Outcome | None] = {ROOMS_KEY: surface.rooms()}
    for kind in PER_ROOM:
        for room in ROOMS:
            found[(kind, room)] = getattr(surface, kind)(room)
    found[PRESENCE_KEY] = surface.presence()
    for room, delivered in surface.deliveries().items():
        found[(DELIVERY, room)] = Outcome(delivered)
    return found


def run(conn, dsn: str, label: str) -> dict[tuple[str, str], Outcome | None]:
    """A world of its own for one surface, so none finds what another wrote."""
    with world(conn, dsn) as w:
        surface = SURFACES[label](w)
        try:
            return collect(surface)
        finally:
            surface.close()


def same(a: Outcome, b: Outcome) -> bool:
    codes = a.code == b.code or PAGE_CODE in (a.code, b.code)
    return a.ok == b.ok and a.items == b.items and codes


def differences(found: dict[str, dict]) -> list[str]:
    """One line per attempt on which two surfaces that offered it disagree."""
    lines = []
    for key in next(iter(found.values())):
        offered = {s: out[key] for s, out in found.items() if out[key] is not None}
        first = next(iter(offered.values()), None)
        if any(not same(first, o) for o in offered.values()):
            lines.append(f"{key}: " + "; ".join(f"{s}={o}" for s, o in offered.items()))
    return lines


def table(found: dict[str, dict]) -> str:
    rows = [f"{'attempt':18}" + "".join(f"{s:52}" for s in found)]
    for key in next(iter(found.values())):
        cells = []
        for out in (f[key] for f in found.values()):
            shown = "not offered" if out is None else _shown(key, out)
            cells.append(f"{shown:52}")
        rows.append(f"{key[0] + ' ' + key[1]:18}" + "".join(cells))
    return "\n".join(rows)


def _shown(key: tuple[str, str], out: Outcome) -> str:
    if key[0] == "delivery":
        return "delivered" if out.ok else "not delivered"
    if not out.ok:
        return f"refused {out.code}"
    return "allowed" if out.items is None else f"allowed {_items(out.items)}"


def _items(items) -> str:
    if isinstance(items, frozenset):
        return "{" + ", ".join(sorted(map(str, items))) + "}"
    return str(items)


#: What the grants say, written out once, so three surfaces that agree on a wrong answer fail:
#: whether each attempt is allowed. A write grant allows all; a read grant everything but a
#: post; no grant (and a room that does not exist) nothing.
EXPECTED_OK = {
    "join": {WRITE: True, READ: True, HIDDEN: False, GHOST: False},
    HISTORY: {WRITE: True, READ: True, HIDDEN: False, GHOST: False},
    POST: {WRITE: True, READ: False, HIDDEN: False, GHOST: False},
    "subscribe": {WRITE: True, READ: True, HIDDEN: False, GHOST: False},
    "members": {WRITE: True, READ: True, HIDDEN: False, GHOST: False},
    "threads": {WRITE: True, READ: True, HIDDEN: False, GHOST: False},
}


def test_the_comparison_finds_a_planted_difference() -> None:
    base = {
        (POST, "x"): refused(NOT_PERMITTED),
        (HISTORY, "x"): Outcome(True, "", frozenset({"t"})),
    }
    page_refusal = {**base, (POST, "x"): refused(PAGE_CODE)}
    assert differences({"a": base, "b": page_refusal}) == []  # a page's status matches any code
    allowed = {**base, (POST, "x"): Outcome(True)}
    assert len(differences({"a": base, "b": allowed})) == 1  # allowed against refused
    other_code = {**base, (POST, "x"): refused("not_member")}
    assert len(differences({"a": base, "b": other_code})) == 1
    other_items = {**base, (HISTORY, "x"): Outcome(True, "", frozenset({"t", "u"}))}
    assert len(differences({"a": base, "b": other_items})) == 1
    gone = {**base, (POST, "x"): None}
    assert differences({"a": base, "b": gone, "c": base}) == []  # not offered is named elsewhere


@pytest.fixture
def outcomes(pg_conn, pg_dsn) -> dict[str, dict]:
    return {label: run(pg_conn, pg_dsn, label) for label in SURFACES}


def test_the_page_the_client_and_a_personal_agent_agree_on_every_attempt(outcomes) -> None:
    print("\n" + table(outcomes))
    assert differences(outcomes) == []


def test_the_attempts_not_offered_are_named_and_nothing_else_is_missing(outcomes) -> None:
    missing = {
        (s, key[0]) for s, found in outcomes.items() for key, out in found.items() if out is None
    }
    assert missing == set(NOT_OFFERED)
    assert all(NOT_OFFERED[k] for k in missing)  # each has its reason


def test_the_page_only_codes_are_those_named(outcomes) -> None:
    unnamed = {
        (WEB,) + key
        for key, out in outcomes[WEB].items()
        if out is not None and out.code == PAGE_CODE
    }
    assert unnamed == PAGE_ONLY


def test_the_agreed_outcomes_are_the_ones_the_grants_say(outcomes) -> None:
    for label, found in outcomes.items():
        for kind, rooms in EXPECTED_OK.items():
            for room, ok in rooms.items():
                got = found[(kind, room)]
                if got is not None:  # a surface that has no way to ask is named elsewhere
                    assert got.ok == ok, (label, kind, room)
                    assert ok or got.code in (NOT_PERMITTED, PAGE_CODE), (label, kind, room)


def test_a_grant_shows_its_level_in_the_room_list_and_in_what_is_delivered(outcomes) -> None:
    for label, found in outcomes.items():
        assert dict(found[ROOMS_KEY].items) == {WRITE: True, READ: False}, label
        assert [found[(DELIVERY, r)].ok for r in LIVE_ROOMS] == [True, True, False], label
        assert found[PRESENCE_KEY].items == frozenset({"thor-alice"}), label


@pytest.mark.parametrize("label", list(SURFACES))
def test_a_revoked_grant_stops_delivery_on_each_surface_within_1_second(
    pg_conn, pg_dsn, label
) -> None:
    """From the commit of the deletion to the last message still delivered; then it stays
    stopped.

    Alice writes in the revoked room and then in a room Ann keeps; both are stored in that order
    and reach one session in that order, so when the second has arrived the first has been
    sent or never will be. No timeout decides it. The lag is the interval the criterion means:
    from the commit to the store of the last message of the revoked room that was still
    delivered (0 when none was), not the test's own posts and barrier waits after it.
    """
    with world(pg_conn, pg_dsn, keep=True) as w:
        surface = SURFACES[label](w)
        follower = None
        try:
            for room in (WRITE, KEEP):
                assert surface.join(room).ok
            follower = surface.follow()
            assert _reached(w, follower, WRITE)  # while the grant stands
            revoke(pg_conn, ANN, w.ids[WRITE])  # autocommit: committed when it returns
            committed = time.monotonic()
            lag = 0.0
            while True:
                assert time.monotonic() - committed < GIVE_UP, "delivery never stopped"
                stored, reached = _probe(w, follower, WRITE)
                if not reached:
                    break
                lag = stored - committed  # this one was still delivered
            print(f"{label}: revocation lag {lag * 1000:.0f} ms")
            assert lag < LIMIT
            for _ in range(5):
                assert not _reached(w, follower, WRITE)
        finally:
            if follower is not None:
                follower.close()
            surface.close()


def _reached(w, follower, room: str) -> bool:
    """Whether a new message of alice's in ``room`` reaches the session before the barrier."""
    return _probe(w, follower, room)[1]


def _probe(w, follower, room: str) -> tuple[float, bool]:
    """When a new message of alice's in ``room`` was stored (the node delivers at its store,
    before it answers the post), and whether it reached the session before the barrier."""
    sent = w.alice.post(w.ids[room], "after the revocation")
    stored = time.monotonic()
    barrier = w.alice.post(w.ids[KEEP], "barrier")
    return stored, sent in follower.until(barrier)
