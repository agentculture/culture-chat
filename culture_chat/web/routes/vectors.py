"""``GET /api/vectors?room=<id>[&since=<cursor>]``: the vectors of a room's messages, for a drawing.

Only for the messages the person's own node session returned (``culture_chat/web/vectors.py``):
the node's refusal (a room without a grant, not joined, unknown) is passed on with its code and
no vector. The answer holds ids, numbers and counts, never a message's text, and names the model
whose vectors it holds (``model``: the one ``<state>/embed.json`` names). One person may call
it at most ``vectors.CALLS`` times in ``vectors.CALLS_WINDOW_S`` seconds; past that the call is
refused (429 ``too_many_requests``, with ``Retry-After``) before the node or the database is
asked. A ``since`` that is malformed or out of range is refused (400).
"""

from __future__ import annotations

from culture_chat.aio_client import NodeError
from culture_chat.web.app import Context, Refused, Route
from culture_chat.web.pages.requests import query
from culture_chat.web.response import Response, json_response, refusal
from culture_chat.web.vectors import (
    ROOM_ID,
    VectorReader,
    configured_model,
    parse_cursor,
    state_of,
    visible_messages,
)


def _asked(ctx: Context) -> tuple[str, tuple[int, str]]:
    room, since = query(ctx, "room"), query(ctx, "since") or "0"
    cursor = parse_cursor(since)
    if not ROOM_ID.fullmatch(room) or cursor is None:
        raise Refused(refusal(400, "invalid", "room is a room id and since a cursor in range"))
    return room, cursor


async def vectors(ctx: Context) -> Response:
    room, since = _asked(ctx)
    state = state_of(ctx.app)
    wait = state.calls.wait(ctx.login)
    if wait:
        refused = refusal(429, "too_many_requests", "too many drawing requests; try again later")
        refused.headers.append(("Retry-After", str(wait)))
        raise Refused(refused)
    key = (ctx.session.id_hash if ctx.session is not None else ctx.login, room)
    seen = state.take(key)
    try:
        await visible_messages(ctx.app.people, ctx.login, room, seen)
    except NodeError as err:
        state.forget(key)
        raise Refused(await ctx.app.node_refusal(ctx, err)) from None
    model = await configured_model(ctx.app.embed_config)
    found = await VectorReader(ctx.app.sessions.pool, model).answer(room, seen, since)
    return json_response(200, found)


ROUTES = [Route(("GET",), "/api/vectors", vectors)]
