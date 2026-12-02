"""``/api/events``: the one event stream of a page, whatever number of rooms it shows.

Server-sent events (``text/event-stream``) of everything the person's node session receives:
``event: chat`` with ``id`` the event's position in the node's log and ``data`` the node's
event frame (``{"position", "event"}``). The stream starts with ``retry: 3000`` and an
``event: ready``; a comment line every 15 seconds keeps it open through the proxy. It ends when
the reader falls behind (``people.Stream``), at sign-out, when the node ends the person's
session, and when the browser session reaches its 30 days.

Only ``POST``: the page reads the stream with ``fetch``, which sends ``Origin`` on a POST, and
the stream needs the page's Origin and Host. A same-origin ``EventSource`` (a GET) sends no
Origin (seen in headless Chrome 157), so it could never pass the guard; the GET form was
removed so there is one way in.
"""

from __future__ import annotations

import asyncio

from culture_chat.web.app import Context, Refused, Route, Streaming
from culture_chat.web.people import Stream, sse
from culture_chat.web.response import Response, refusal

HEARTBEAT = 15.0
RETRY_MS = 3000


async def events(ctx: Context) -> Streaming:
    await ctx.node()
    people, session = ctx.app.people, ctx.session
    stream = Stream(ctx.config.stream_buffer, session.id_hash)
    if not people.attach(ctx.login, stream):
        raise Refused(refusal(503, "node_unavailable", "the chat node closed; try again"))
    loop = asyncio.get_running_loop()
    ends = loop.time() + session.seconds_left

    async def run(writer) -> None:
        stream.abort = writer.transport.abort
        try:
            writer.write(f"retry: {RETRY_MS}\n\n".encode() + sse("ready", {}))
            await writer.drain()
            while not stream.ended and loop.time() < ends:
                data = await stream.next(min(HEARTBEAT, max(0.0, ends - loop.time())))
                if stream.ended:
                    break
                writer.write(data if data is not None else b": ping\n\n")
                await writer.drain()
        finally:
            people.detach(ctx.login, stream)

    response = Response(200, content_type="text/event-stream; charset=utf-8")
    response.headers.append(("X-Accel-Buffering", "no"))
    return Streaming(response, run)


ROUTES = [Route(("POST",), "/api/events", events, stream=True)]
