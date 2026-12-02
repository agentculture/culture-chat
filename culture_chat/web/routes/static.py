"""``GET /static/<version>/<name>``: the pages' stylesheet, scripts and icon (``assets.py``).

Not personal: no guard, no proof, no session, and nothing of a person in any of them. Each file
is one route, so a name that is not one of the package's files is ``404``.
"""

from __future__ import annotations

from culture_chat.web.app import Context, Route
from culture_chat.web.assets import ASSETS, Asset
from culture_chat.web.response import Response


def _serve(asset: Asset):
    async def serve(_ctx: Context) -> Response:
        return Response(200, asset.body, asset.content_type)

    return serve


ROUTES = [Route(("GET",), path, _serve(asset), personal=False) for path, asset in ASSETS.items()]
