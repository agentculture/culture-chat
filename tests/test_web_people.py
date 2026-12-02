"""A person's node session is kept only once it is subscribed, and no lock outlives its users.

A session opened but not subscribed (the subscribe refused, or the request cancelled while it
waited) is closed and never reused: a reused one would leave the person's streams silent. The
per-login locks are removed once no caller holds or waits for them, so they do not grow with
every login that ever tried.
"""

from __future__ import annotations

import asyncio

import pytest

import culture_chat.web.people as people_module
from culture_chat.aio_client import NodeError
from culture_chat.web.people import People

EMAIL = "p@example.com"


class FakeSession:
    def __init__(self, subscribe) -> None:
        self.closed = False
        self._subscribe = subscribe

    async def subscribe(self) -> int:
        return await self._subscribe()

    async def close(self) -> None:
        self.closed = True


def _plant(monkeypatch, subscribe) -> list[FakeSession]:
    opened: list[FakeSession] = []

    async def fake_open(*args, **kwargs) -> FakeSession:
        del args, kwargs
        session = FakeSession(subscribe)
        opened.append(session)
        return session

    monkeypatch.setattr(people_module.AsyncSession, "open", fake_open)
    return opened


def test_a_cancelled_subscribe_closes_the_session_and_keeps_nothing(monkeypatch) -> None:
    async def never() -> int:
        await asyncio.Event().wait()
        return 0

    opened = _plant(monkeypatch, never)

    async def main() -> None:
        people = People("/nonexistent", "a", "b")
        task = asyncio.create_task(people.session(EMAIL))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert opened[0].closed
        assert len(people) == 0
        assert people._locks == {}

    asyncio.run(main())


def test_a_refused_subscribe_closes_the_session_and_keeps_nothing(monkeypatch) -> None:
    async def refused() -> int:
        raise NodeError("not_permitted", "no")

    opened = _plant(monkeypatch, refused)

    async def main() -> None:
        people = People("/nonexistent", "a", "b")
        with pytest.raises(NodeError):
            await people.session(EMAIL)
        assert opened[0].closed
        assert len(people) == 0
        assert people._locks == {}

    asyncio.run(main())


def test_a_subscribed_session_is_kept_and_reused_and_its_lock_released(monkeypatch) -> None:
    async def fine() -> int:
        return 7

    opened = _plant(monkeypatch, fine)

    async def main() -> None:
        people = People("/nonexistent", "a", "b")
        first, second = await asyncio.gather(people.session(EMAIL), people.session(EMAIL))
        assert first is second
        assert len(opened) == 1
        assert len(people) == 1
        assert people._locks == {}

    asyncio.run(main())
