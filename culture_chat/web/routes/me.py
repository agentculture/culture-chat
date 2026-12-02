"""``GET /api/me``: who the request is signed in as, while the node still accepts the person."""

from __future__ import annotations

from culture_chat.web.app import Context, Route, me
from culture_chat.web.response import Response, json_response


async def who(ctx: Context) -> Response:
    await ctx.node()  # a person the node stopped approving is refused here too
    return json_response(200, me(ctx))


ROUTES = [Route(("GET",), "/api/me", who)]
