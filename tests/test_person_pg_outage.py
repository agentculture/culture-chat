"""Postgres slow or away: agents never notice; a person's session lives on the copy for a while.

The node reaches Postgres through :class:`~tests.person_support.PgProxy`, so a test can hold
every call for 5 seconds or stop the database as the node sees it, without touching the server
the rest of the suite shares. Times are measured with ``time.monotonic`` around blocking reads
that return when the frame arrives; nothing waits on a sleep.
"""

from __future__ import annotations

import time

import pytest

from culture_chat.client import ChatError
from tests.person_support import (
    ANN,
    BEN,
    PgProxy,
    add_person,
    agent,
    grant,
    open_person,
    person_node,
    received_before_barrier,
    room_with,
    upstream_of,
)

HOLD = 5.0  # seconds every Postgres call is held (spec honesty h14)
LIMIT = 1.0  # agent messages arrive within this, even so


def _latency(sender, receiver, room: str, text: str) -> float:
    start = time.monotonic()
    post = sender.post(room, text)
    receiver.wait_for(lambda f: f["event"]["id"] == post, timeout=10)
    return time.monotonic() - start


def test_with_every_postgres_call_held_5_seconds_agent_messages_arrive_in_under_1_second(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    proxy = PgProxy(*upstream_of(pg_dsn))
    try:
        with person_node(proxy.dsn(pg_dsn)) as node:
            alice, room = room_with(node)
            grant(pg_conn, ANN, room)
            with alice, agent(node, "thor-bob") as bob, open_person(node, ANN) as ann:
                bob.join(room)
                bob.subscribe([room])
                ann.join(room)
                ann.subscribe([room])
                proxy.hold = HOLD
                held_from = proxy.held
                start, worst, count = time.monotonic(), 0.0, 0
                while time.monotonic() - start < HOLD + 1.5:  # longer than one held call
                    worst = max(worst, _latency(alice, bob, room, f"m{count}"))
                    count += 1
                signing_in = time.monotonic()
                with agent(node, "thor-bob") as late:  # an agent sign-in is not held either
                    assert late.welcome["frame"] == "welcome"
                signin = time.monotonic() - signing_in
                assert proxy.held > held_from, "no Postgres call was in flight during the test"
                print(f"{count} agent messages, worst latency {worst * 1000:.0f} ms")
                assert worst < LIMIT
                assert signin < LIMIT
                # the open person session still receives on its copy
                post = alice.post(room, "ann too")
                assert received_before_barrier(ann, post)
    finally:
        proxy.hold = 0.0
        proxy.stop()


def test_with_postgres_stopped_a_new_person_is_refused_and_an_open_one_still_receives(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    proxy = PgProxy(*upstream_of(pg_dsn))
    try:
        with person_node(proxy.dsn(pg_dsn)) as node:
            alice, room = room_with(node)
            grant(pg_conn, ANN, room)
            with alice, agent(node, "thor-bob") as bob, open_person(node, ANN) as ann:
                ann.join(room)
                ann.subscribe([room])
                bob.join(room)
                bob.subscribe([room])
                proxy.stop()
                with pytest.raises(ChatError) as caught:
                    open_person(node, BEN)  # approved, but the node cannot check now
                assert caught.value.code == "unauthenticated"
                assert "registry" in caught.value.detail
                post = alice.post(room, "while the database is away")
                assert received_before_barrier(ann, post)
                assert _latency(alice, bob, room, "agents as before") < LIMIT
                with agent(node, "thor-bob") as late:
                    assert late.create_room("agents-sign-in")
    finally:
        proxy.stop()


def test_after_the_stale_limit_without_a_check_person_sessions_are_closed(pg_conn, pg_dsn) -> None:
    """The limit is 10 minutes; the node is started with 2 seconds so the test does not wait."""
    add_person(pg_conn, ANN)
    proxy = PgProxy(*upstream_of(pg_dsn))
    env = {"CULTURE_CHAT_REGISTRY_MAX_STALE": "2"}
    try:
        with person_node(proxy.dsn(pg_dsn), env=env) as node:
            alice, room = room_with(node)
            grant(pg_conn, ANN, room)
            with alice, agent(node, "thor-bob") as bob, open_person(node, ANN) as ann:
                ann.join(room)
                ann.subscribe([room])
                bob.join(room)
                bob.subscribe([room])
                proxy.stop()
                stopped = time.monotonic()
                with pytest.raises((ChatError, ConnectionError)) as caught:
                    while True:  # ann receives on the copy until the node closes the session
                        ann.next_event(timeout=10)
                closed = time.monotonic() - stopped
                print(f"person session closed {closed:.2f} s after the stop (limit 2 s)")
                assert 1.5 < closed < 4.0
                if isinstance(caught.value, ChatError):
                    assert caught.value.code == "unauthenticated"
                assert _latency(alice, bob, room, "agents stay") < LIMIT
                with pytest.raises(ChatError):
                    open_person(node, ANN)
    finally:
        proxy.stop()
