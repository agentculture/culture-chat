"""The node client that does not block (``culture_chat/aio_client.py``), against a real node.

It is what the web program holds one of per signed-in person. Its requests wait on their own
answers, events go to a callback that must not block, and a slow consumer elsewhere never
stops it reading.
"""

from __future__ import annotations

import asyncio

import pytest

from culture_chat.aio_client import AsyncSession, NodeError
from tests.person_support import ANN, BEN, WEB, add_person, room_with


def test_a_person_session_reads_rooms_posts_and_receives_events(pg_conn, pg_dsn) -> None:
    from tests.person_support import person_node

    with person_node(pg_dsn) as node:
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))

        async def run() -> tuple:
            events: list[dict] = []
            arrived = asyncio.Event()

            def on_event(frame: dict) -> None:
                events.append(frame)
                if frame["event"]["data"].get("text") == "from alice":
                    arrived.set()

            session = await AsyncSession.open(
                node.socket, WEB, node.secrets[WEB], person=ANN.upper(), on_event=on_event
            )
            try:
                assert session.participant == {"kind": "person", "email": ANN}
                assert [r["id"] for r in await session.rooms()] == [room]
                await session.join(room)
                await session.subscribe()
                mine = await session.post(room, "from ann")
                await asyncio.to_thread(alice.post, room, "from alice")
                await asyncio.wait_for(arrived.wait(), 10)
                with pytest.raises(NodeError) as caught:
                    await session.send("room.create", {"name": "x", "scope": {"mode": "local"}})
                return mine, events, caught.value.code
            finally:
                await session.close()

        mine, events, code = asyncio.run(run())
        texts = [f["event"]["data"].get("text") for f in events]
        assert "from alice" in texts
        assert "from ann" in texts
        assert any(f["event"]["id"] == mine for f in events)
        assert code in ("not_permitted", "invalid")


def test_a_refused_person_raises_the_nodes_code(pg_conn, pg_dsn) -> None:
    from tests.person_support import person_node

    add_person(pg_conn, BEN, state="invited")
    with person_node(pg_dsn) as node:

        async def run(email: str, account: str) -> str:
            with pytest.raises(NodeError) as caught:
                await AsyncSession.open(node.socket, account, node.secrets[account], person=email)
            return caught.value.code

        assert asyncio.run(run(BEN, WEB)) == "suspended"
        assert asyncio.run(run("nobody@example.com", WEB)) == "unauthenticated"
        assert asyncio.run(run(ANN, "thor-alice")) == "not_permitted"


def test_a_callback_that_is_slow_elsewhere_does_not_stop_the_reader(pg_conn, pg_dsn) -> None:
    """Two sessions on one loop: one's consumer never runs; the other's events still arrive."""
    from tests.person_support import person_node

    with person_node(pg_dsn) as node:
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        add_person(pg_conn, BEN, rooms=(room,))

        async def run() -> int:
            stuck: asyncio.Queue = asyncio.Queue(maxsize=1)  # nobody ever reads it
            dropped = 0

            def on_stuck(frame: dict) -> None:
                nonlocal dropped
                try:
                    stuck.put_nowait(frame)
                except asyncio.QueueFull:
                    dropped += 1

            done = asyncio.Event()
            ann = await AsyncSession.open(
                node.socket, WEB, node.secrets[WEB], person=ANN, on_event=on_stuck
            )
            ben = await AsyncSession.open(
                node.socket,
                WEB,
                node.secrets[WEB],
                person=BEN,
                on_event=lambda f: f["event"]["data"].get("text") == "last" and done.set(),
            )
            try:
                for session in (ann, ben):
                    await session.join(room)
                    await session.subscribe()
                for n in range(50):
                    await asyncio.to_thread(alice.post, room, f"m{n}")
                await asyncio.to_thread(alice.post, room, "last")
                await asyncio.wait_for(done.wait(), 10)
                return dropped
            finally:
                await ann.close()
                await ben.close()

        assert asyncio.run(run()) > 0


def test_the_web_programs_own_session_is_an_agent_at_protocol_2(pg_dsn) -> None:
    from tests.person_support import person_node

    with person_node(pg_dsn) as node:

        async def run() -> tuple:
            session = await AsyncSession.open(node.socket, WEB, node.secrets[WEB])
            try:
                return session.participant, session.protocol, await session.peers()
            finally:
                await session.close()

        participant, protocol, peers = asyncio.run(run())
        assert participant == {"kind": "agent", "id": WEB}
        assert protocol == 2
        assert peers == []
