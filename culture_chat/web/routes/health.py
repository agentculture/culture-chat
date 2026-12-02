"""``GET /health``: that the program answers. Nothing personal, under any Host."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable

from culture_chat.web.app import Context, Route
from culture_chat.web.response import Response, json_response


def health(ctx: Context) -> Awaitable[Response]:
    """Nothing to wait for: the awaitable the route table expects, answered at once."""
    return asyncio.sleep(0, json_response(200, {"ok": True}))


ROUTES = [Route(("GET",), "/health", health, personal=False)]
