"""``/api/events``: the one event stream of a page, whatever number of rooms it shows.

Server-sent events (``text/event-stream``) of everything the person's node session receives:
``event: chat`` with ``id`` the event's position in the node's log and ``data`` the node's
event frame (``{"position", "event"}``). The stream starts with ``retry: 3000`` and an
``event: ready``; a comment line every 15 seconds keeps it open through the proxy. It ends when
the reader falls behind (``people.Stream``), when it is replaced by a newer page of the person,
at sign-out, when the node ends the person's session, and when the browser session reaches its
30 days.

A reader that stops reading never holds its connection: every write waits at most
:data:`WRITE_DEADLINE` for the reader, and every end of the stream aborts the connection at once,
even while a write is waiting (the writes run in their own task, which the end cancels).

Only ``POST``: the page reads the stream with ``fetch``, which sends ``Origin`` on a POST, and
the stream needs the page's Origin and Host. A same-origin ``EventSource`` (a GET) sends no
Origin (seen in headless Chrome 157), so it could never pass the guard; the GET form was
removed so there is one way in. ``GET`` and ``HEAD`` are answered 405.
"""

from __future__ import annotations

import asyncio
import contextlib

from culture_chat.web import weblog
from culture_chat.web.app import Context, Refused, Route, Streaming
from culture_chat.web.httpio import WRITE_DEADLINE
from culture_chat.web.people import Stream, sse
from culture_chat.web.response import Response, refusal

HEARTBEAT = 15.0
RETRY_MS = 3000


async def _write(writer, data: bytes) -> None:
    writer.write(data)
    await asyncio.wait_for(writer.drain(), WRITE_DEADLINE)


def _log_event(stream: Stream, who: str) -> None:
    position, kind, wall_ms = stream.mark
    stream.written += 1
    lag = weblog.lag_ms(wall_ms)
    weblog.log(f"event position={position} type={kind} lag_ms={lag} person={who}")


async def _pump(writer, stream: Stream, ends: float, who: str = "-") -> None:
    """Write the stream's events until it ends; each write bounded by the deadline."""
    loop = asyncio.get_running_loop()
    await _write(writer, f"retry: {RETRY_MS}\n\n".encode() + sse("ready", {}))
    while not stream.ended and loop.time() < ends:
        data = await stream.next(min(HEARTBEAT, max(0.0, ends - loop.time())))
        if stream.ended:
            break
        await _write(writer, data if data is not None else b": ping\n\n")
        if data is not None and stream.mark is not None:
            _log_event(stream, who)


async def _serve(writer, stream: Stream, ends: float, who: str = "-") -> None:
    """Run the writes until they finish or the stream ends, whichever is first."""
    loop = asyncio.get_running_loop()
    pump = asyncio.ensure_future(_pump(writer, stream, ends, who))
    ended = asyncio.ensure_future(stream.done.wait())
    timer = loop.call_at(ends, stream.end, "expired")
    try:
        await asyncio.wait({pump, ended}, return_when=asyncio.FIRST_COMPLETED)
        if pump.done():
            pump.result()  # raises for a write past its deadline or a dropped connection
    except BaseException:
        stream.end("failed")  # aborts the connection
        raise
    finally:
        timer.cancel()
        for task in (pump, ended):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def events(ctx: Context) -> Streaming:
    await ctx.node()
    people, session = ctx.app.people, ctx.session
    stream = Stream(ctx.config.stream_buffer, session.id_hash)
    if not people.attach(ctx.login, stream):
        raise Refused(refusal(503, "node_unavailable", "the chat node closed; try again"))
    ends = asyncio.get_running_loop().time() + session.seconds_left

    async def run(writer) -> None:
        stream.abort = writer.transport.abort
        who, loop = weblog.tag(ctx.login), asyncio.get_running_loop()
        opened = loop.time()
        weblog.log(f"stream opened person={who}")
        try:
            await _serve(writer, stream, ends, who)
        finally:
            people.detach(ctx.login, stream)
            weblog.log(
                f"stream closed why={stream.ended or 'gone'} seconds={round(loop.time() - opened)} "
                f"events={stream.written} person={who}"
            )

    response = Response(200, content_type="text/event-stream; charset=utf-8")
    response.headers.append(("X-Accel-Buffering", "no"))
    return Streaming(response, run)


ROUTES = [Route(("POST",), "/api/events", events, stream=True)]
