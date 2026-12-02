"""``GET /api/vectors?room=<id>[&since=<cursor>]``: the vectors of a room's messages, for a drawing.

Only for the messages the person's own node session returned (``culture_chat/web/vectors.py``):
the node's refusal (a room without a grant, not joined, unknown) is passed on with its code and
no vector. The answer holds ids, numbers and counts, never a message's text.
"""

from __future__ import annotations

from culture_chat.aio_client import NodeError
from culture_chat.web.app import Context, Refused, Route
from culture_chat.web.pages.requests import query
from culture_chat.web.response import Response, json_response, refusal
from culture_chat.web.vectors import CURSOR, ROOM_ID, VectorReader, visible_messages


def _asked(ctx: Context) -> tuple[str, int]:
    room, since = query(ctx, "room"), query(ctx, "since") or "0"
    if not ROOM_ID.fullmatch(room) or not CURSOR.fullmatch(since):
        raise Refused(refusal(400, "invalid", "room is a room id and since a cursor"))
    return room, int(since)


async def vectors(ctx: Context) -> Response:
    room, since = _asked(ctx)
    try:
        ids = await visible_messages(ctx.app.people, ctx.login, room)
    except NodeError as err:
        raise Refused(await ctx.app.node_refusal(ctx, err)) from None
    found = await VectorReader(ctx.app.sessions.pool).answer(room, ids, since)
    return json_response(200, found)


ROUTES = [Route(("GET",), "/api/vectors", vectors)]
