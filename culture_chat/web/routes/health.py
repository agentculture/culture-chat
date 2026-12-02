"""``GET /health``: that the program answers. Nothing personal, under any Host."""

from __future__ import annotations

from culture_chat.web.app import Context, Route
from culture_chat.web.response import Response, json_response


async def health(ctx: Context) -> Response:
    return json_response(200, {"ok": True})


ROUTES = [Route(("GET",), "/health", health, personal=False)]
