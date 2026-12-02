"""``POST /api/session`` signs in; ``POST /api/session/end`` signs out.

Sign-in: the proxy's statement of the user names the person; the node decides at
``hello.person`` whether that person is approved (the web program reads no people). Only then
is a session made: a random id in the cookie, its hash in ``web_sessions``. A cookie the request
already carried is ended first. Sign-out removes the session's row and ends the streams opened
under it; the person's node session is closed when no page of theirs still reads it.
"""

from __future__ import annotations

from culture_chat.web.app import Context, Route, me
from culture_chat.web.response import (
    Response,
    clear_cookie,
    cookie_value,
    json_response,
    set_cookie,
)
from culture_chat.web.sessions import TOTAL_SECONDS


async def sign_in(ctx: Context) -> Response:
    await ctx.node()  # refused unless the node accepts the person now
    app = ctx.app
    old = cookie_value(ctx.request.header("cookie"))
    if old:
        found = await app.sessions.lookup(old)
        if found is not None:
            await app.end_session(found)
    session_id = await app.sessions.create(ctx.login)
    return json_response(200, me(ctx), [set_cookie(session_id, TOTAL_SECONDS)])


async def sign_out(ctx: Context) -> Response:
    await ctx.app.end_session(ctx.session)
    await ctx.app.people.drop_if_unused(ctx.login)
    return json_response(200, {"signed_out": True}, [clear_cookie()])


ROUTES = [
    Route(("POST",), "/api/session", sign_in, signs_in=True),
    Route(("POST",), "/api/session/end", sign_out),
]
