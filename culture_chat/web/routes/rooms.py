"""``GET /api/rooms``: the node's ``rooms`` query on the person's own session.

The node answers only the rooms the person may see (``docs/protocol/client-v2.md``); the web
program passes the answer on and adds nothing.
"""

from __future__ import annotations

from culture_chat.aio_client import NodeError
from culture_chat.web.app import Context, Refused, Route
from culture_chat.web.response import Response, json_response


async def rooms(ctx: Context) -> Response:
    session = await ctx.node()
    try:
        found = await session.rooms()
    except NodeError as err:
        raise Refused(await ctx.app.node_refusal(ctx, err)) from None
    return json_response(200, {"rooms": found})


ROUTES = [Route(("GET",), "/api/rooms", rooms)]
