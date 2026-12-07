"""``POST /api/session`` signs in; ``POST /api/session/end`` signs out.

Sign-in: the proxy's statement of the user names the person; the node decides at
``hello.person`` whether that person is approved (the web program reads no people). Only then
is a session made: a random id in the cookie, its hash in ``web_sessions``. A cookie the request
already carried is ended first. A person holds at most 20 live sessions: a new one past it ends
the oldest (its row and its streams). One login may try to sign in at most 10 times a minute
(``limits.py``); past it the attempt is refused 429 before the node is asked. Sign-out removes
the session's row and ends the streams opened under it; the person's node session is closed
when no page of theirs still reads it.
"""

from __future__ import annotations

from culture_chat.web.app import Context, Refused, Route, me
from culture_chat.web.response import (
    Response,
    clear_cookie,
    cookie_value,
    json_response,
    refusal,
    set_cookie,
)
from culture_chat.web.sessions import TOTAL_SECONDS


async def sign_in(ctx: Context) -> Response:
    app = ctx.app
    wait = app.sign_ins.wait(ctx.login)
    if wait:
        refused = refusal(429, "too_many_sign_ins", "too many sign-ins; try again later")
        refused.headers.append(("Retry-After", str(wait)))
        raise Refused(refused)
    await ctx.node()  # refused unless the node accepts the person now
    old = cookie_value(ctx.request.header("cookie"))
    # The new session first: if the database goes away here, the old one is still there.
    session_id, ended = await app.sessions.create(ctx.login)
    if old:
        found = await app.sessions.lookup(old)
        if found is not None:
            await app.end_session(found)
    for id_hash in ended:
        app.people.end_streams(ctx.login, id_hash)
    return json_response(200, me(ctx), [set_cookie(session_id, TOTAL_SECONDS)])


async def sign_out(ctx: Context) -> Response:
    await ctx.app.end_session(ctx.session)
    await ctx.app.people.drop_if_unused(ctx.login)
    return json_response(200, {"signed_out": True}, [clear_cookie()])


ROUTES = [
    Route(("POST",), "/api/session", sign_in, signs_in=True),
    Route(("POST",), "/api/session/end", sign_out),
]
