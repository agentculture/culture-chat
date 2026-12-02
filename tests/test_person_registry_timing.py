"""A change in Postgres reaches a person's open session within 1 second (measured, not assumed).

Revocation: from the moment the grant's deletion commits, an agent posts in the room again and
again; after each post the person's own barrier event (``received_before_barrier``) says, with
no timeout, whether the post was delivered. The measured lag is the time from the commit to the
first post that was not delivered; every later post must stay undelivered. The node runs with
its default refresh interval. The lag is printed, so a CI log shows the value it measured.
"""

from __future__ import annotations

import time

import pytest

from culture_chat.client import ChatError
from tests.person_support import (
    ANN,
    add_person,
    grant,
    open_person,
    person_node,
    received_before_barrier,
    revoke,
    room_with,
    set_state,
)

LIMIT = 1.0  # seconds (spec c17 / honesty h15)
GIVE_UP = 10.0  # a broken node fails the test here instead of hanging it


def test_a_revoked_grant_stops_delivery_on_the_open_session_within_1_second(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        alice, room = room_with(node)
        grant(pg_conn, ANN, room)
        with alice, open_person(node, ANN) as ann:
            ann.join(room)
            ann.subscribe([room])
            before = alice.post(room, "while granted")
            assert received_before_barrier(ann, before)

            revoke(pg_conn, ANN, room)  # autocommit: committed when this returns
            committed = time.monotonic()
            lag = None
            while lag is None:
                posted_at = time.monotonic()
                assert posted_at - committed < GIVE_UP, "delivery never stopped"
                post = alice.post(room, "after the revocation")
                if not received_before_barrier(ann, post):
                    lag = posted_at - committed
            print(f"revocation lag: {lag * 1000:.0f} ms")  # the measured value, for the log
            assert lag < LIMIT
            for _ in range(5):  # it stays stopped
                assert not received_before_barrier(ann, alice.post(room, "still revoked"))


@pytest.mark.parametrize("state", ["removed", "banned", "deleted"])
def test_a_person_no_longer_approved_has_the_open_session_closed_within_1_second(
    pg_conn, pg_dsn, state
) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            ann.subscribe()
            set_state(pg_conn, ANN, state)
            changed = time.monotonic()
            with pytest.raises((ChatError, ConnectionError)) as caught:
                ann.next_event(timeout=GIVE_UP)  # returns when the node closes the session
            closed = time.monotonic() - changed
            print(f"close after {state}: {closed * 1000:.0f} ms")
            assert closed < LIMIT
            if isinstance(caught.value, ChatError):
                assert caught.value.code == "suspended"


def test_a_person_deleted_from_the_registry_has_the_open_session_closed(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn) as node:
        with open_person(node, ANN) as ann:
            ann.subscribe()
            pg_conn.execute("DELETE FROM people WHERE email = %s", (ANN,))
            changed = time.monotonic()
            with pytest.raises((ChatError, ConnectionError)):
                ann.next_event(timeout=GIVE_UP)
            assert time.monotonic() - changed < LIMIT
