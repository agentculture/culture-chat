"""An event stream whose reader stopped reading is always freed.

A writer whose ``drain`` never returns stands in for a browser that opened a stream and stopped
reading: without a bound such a connection is held for ever, and 512 of them fill the web
program's connections. The stream must end, and its connection be aborted, when it is replaced,
at sign-out, at its browser session's end, and when a write does not finish within the write
deadline.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import culture_chat.web.routes.events as events
from culture_chat.web.people import MAX_STREAMS, People, Person, Stream

EMAIL = "p@example.com"


class StuckWriter:
    """A connection whose peer never reads: ``drain`` never returns."""

    def __init__(self) -> None:
        self.aborted = False
        self.transport = SimpleNamespace(abort=self._abort)

    def _abort(self) -> None:
        self.aborted = True

    def write(self, data: bytes) -> None:
        del data

    async def drain(self) -> None:
        await asyncio.Event().wait()


def _context(seconds_left: float = 3600.0):
    people = People("/nonexistent", "a", "b")
    session = SimpleNamespace(closed=False)
    people._people[EMAIL] = Person(EMAIL, session)

    async def node():
        return session

    return SimpleNamespace(
        login=EMAIL,
        node=node,
        session=SimpleNamespace(id_hash="h", seconds_left=seconds_left),
        config=SimpleNamespace(stream_buffer=4096),
        app=SimpleNamespace(people=people),
    )


async def _started(ctx):
    result = await events.events(ctx)
    writer = StuckWriter()
    task = asyncio.create_task(result.run(writer))
    await asyncio.sleep(0.05)
    assert not task.done()  # blocked in the first drain
    return writer, task


async def _finished(task: asyncio.Task) -> None:
    done, _ = await asyncio.wait({task}, timeout=2.0)
    if not done:
        task.cancel()
    assert done, "the stream still holds its connection"


def _streams(ctx) -> list:
    return ctx.app.people._people[EMAIL].streams


def test_a_stuck_stream_is_freed_when_it_is_replaced() -> None:
    async def main() -> None:
        ctx = _context()
        writer, task = await _started(ctx)
        for _ in range(MAX_STREAMS):
            ctx.app.people.attach(EMAIL, Stream(4096, "other"))
        await _finished(task)
        assert writer.aborted
        assert len(_streams(ctx)) == MAX_STREAMS

    asyncio.run(main())


def test_a_stuck_stream_is_freed_at_sign_out() -> None:
    async def main() -> None:
        ctx = _context()
        writer, task = await _started(ctx)
        assert ctx.app.people.end_streams(EMAIL, "h") == 1
        await _finished(task)
        assert writer.aborted
        assert _streams(ctx) == []

    asyncio.run(main())


def test_a_stuck_stream_is_freed_when_the_node_session_closes() -> None:
    async def main() -> None:
        ctx = _context()
        writer, task = await _started(ctx)
        session = ctx.app.people._people[EMAIL].session
        ctx.app.people._closed(session)
        await _finished(task)
        assert writer.aborted

    asyncio.run(main())


def test_a_stuck_stream_is_freed_at_its_sessions_end() -> None:
    async def main() -> None:
        ctx = _context(seconds_left=0.3)
        writer, task = await _started(ctx)
        await _finished(task)
        assert writer.aborted
        assert _streams(ctx) == []

    asyncio.run(main())


def test_every_write_of_a_stream_is_bounded_by_the_write_deadline(monkeypatch) -> None:
    monkeypatch.setattr(events, "WRITE_DEADLINE", 0.2)

    async def main() -> None:
        ctx = _context()
        writer, task = await _started(ctx)
        await _finished(task)
        with pytest.raises(TimeoutError):
            task.result()
        assert writer.aborted
        assert _streams(ctx) == []

    asyncio.run(main())


def test_a_stream_that_reads_ends_cleanly_at_its_sessions_end() -> None:
    class Reading(StuckWriter):
        def __init__(self) -> None:
            super().__init__()
            self.data = b""

        def write(self, data: bytes) -> None:
            self.data += data

        async def drain(self) -> None:
            return None

    async def main() -> None:
        ctx = _context(seconds_left=0.3)
        result = await events.events(ctx)
        writer = Reading()
        await asyncio.wait_for(result.run(writer), 2.0)
        assert b"event: ready" in writer.data
        assert _streams(ctx) == []

    asyncio.run(main())
