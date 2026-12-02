"""The pages' plain forms: ``POST /sign-in``, ``POST /post`` and ``POST /join``.

They work without the page's script: an ``application/x-www-form-urlencoded`` body, then
``303 See Other`` back to a page. Each passes the app's guard first like every change (the
page's Origin and Host), and the node decides what the person may do; a refusal is a page that
says why. With its script the page posts to ``/api/messages`` instead, which answers JSON.
"""

from __future__ import annotations

from culture_chat.web.app import Context, Refused, Route
from culture_chat.web.pages import views
from culture_chat.web.pages.layout import room_url, thread_url
from culture_chat.web.pages.requests import (
    as_page,
    ask,
    next_page,
    node,
    page,
    redirect,
    signed_in,
)
from culture_chat.web.response import Response
from culture_chat.web.routes import session as session_routes
from culture_chat.web.urlcodec import parse

FORM_TYPE = "application/x-www-form-urlencoded"
MAX_TEXT = 16000
POST_FIELDS = ("room", "text", "thread", "reply_to")


def _bad(status: int, text: str) -> Refused:
    return Refused(page(views.refusal_page("Not sent", text), status))


def form_fields(ctx: Context, allowed: tuple[str, ...]) -> dict[str, str]:
    """The form's fields, each at most once and each one ``allowed``; a refusal page else."""
    kind = (ctx.request.header("content-type") or "").split(";", 1)[0].strip().lower()
    if kind != FORM_TYPE:
        raise _bad(415, "This form is sent as a plain form.")
    try:
        parsed = parse(ctx.request.body.decode("ascii"), max_fields=len(allowed))
    except ValueError:
        raise _bad(400, "The form could not be read.") from None
    if set(parsed) - set(allowed) or any(len(v) != 1 for v in parsed.values()):
        raise _bad(400, "The form holds fields it should not.")
    return {k: v[0] for k, v in parsed.items()}


async def sign_in(ctx: Context) -> Response:
    """Sign in (the proxy's statement of the user, checked by the node), then the page."""
    fields = form_fields(ctx, ("next",))
    try:
        made = await session_routes.sign_in(ctx)
    except Refused as refused:
        raise Refused(as_page(refused.response)) from None
    cookies = [h for h in made.headers if h[0] == "Set-Cookie"]
    return redirect(next_page(fields.get("next", "/")), cookies + ctx.headers)


async def post(ctx: Context) -> Response:
    fields = form_fields(ctx, POST_FIELDS)
    room = fields.get("room", "")
    if not await signed_in(ctx):
        return page(views.sign_in_page(ctx.login, next_page(room_url(room))))
    text = fields.get("text", "").replace("\r\n", "\n")
    if not room or not text.strip():
        raise _bad(400, "Write something before sending.")
    if len(text) > MAX_TEXT:
        raise _bad(413, f"A message holds at most {MAX_TEXT} characters.")
    thread, reply_to = fields.get("thread") or None, fields.get("reply_to") or None
    session = await node(ctx)
    await ask(ctx, session.post(room, text, thread=thread, reply_to=reply_to))
    return redirect(thread_url(room, thread) if thread else room_url(room))


async def join(ctx: Context) -> Response:
    room = form_fields(ctx, ("room",)).get("room", "")
    if not await signed_in(ctx):
        return page(views.sign_in_page(ctx.login, next_page(room_url(room))))
    if not room:
        raise _bad(400, "Name the room to join.")
    session = await node(ctx)
    await ask(ctx, session.join(room))
    return redirect(room_url(room))


ROUTES = [
    Route(("POST",), "/sign-in", sign_in, signs_in=True),
    Route(("POST",), "/post", post, signs_in=True),
    Route(("POST",), "/join", join, signs_in=True),
]
