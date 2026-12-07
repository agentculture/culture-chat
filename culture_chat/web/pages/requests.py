"""What every page route does around its view: the session, the node, and refusals as pages.

The page routes are declared ``signs_in`` (``app.Route``): the app's guard and the private
network proof run first as for every personal route, and the handler itself looks up the
session cookie (:func:`signed_in`), so a browser without a session gets the sign-in page, not a
JSON refusal. The lookup is the app's own rule: a live session made for the same login, else
none (and a session made for another login is ended).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable
from typing import Any

from culture_chat.aio_client import AsyncSession, NodeError
from culture_chat.web.app import Context, Refused
from culture_chat.web.pages import views
from culture_chat.web.pages.layout import HTML_TYPE
from culture_chat.web.response import Response, clear_cookie, cookie_value
from culture_chat.web.urlcodec import parse

#: A page a sign-in may return to: one of the pages, with a plain query.
_NEXT = re.compile(
    r"^/(?:room|thread|threads|runs|drawing|compaction)?(?:\?[A-Za-z0-9=&._%-]{0,400})?$"
)
#: What a refusal's code tells the person.
_TEXTS = {
    "not_approved": "This person may not use the chat now.",
    "node_unavailable": "The chat node did not answer. Try again in a moment.",
    "database_unavailable": "The chat's database did not answer. Try again in a moment.",
    "not_permitted": "This is not allowed here.",
    "not_member": "Join the room first.",
    "thread_closed": "This thread is closed.",
    "archived": "This room is archived.",
    "too_large": "The message is too long.",
    "sign_in_off": "Sign-in is not turned on.",
    "too_many_sign_ins": "Too many sign-ins in a short time. Try again in a minute.",
}


def page(body: bytes, status: int = 200, headers: list[tuple[str, str]] | None = None) -> Response:
    return Response(status, body, HTML_TYPE, list(headers or []))


def redirect(location: str, headers: list[tuple[str, str]] | None = None) -> Response:
    """``303 See Other`` to one of the program's own pages (a path from ``/``)."""
    response = Response(303, b"", HTML_TYPE, list(headers or []))
    response.headers.append(("Location", location))
    return response


def as_page(refusal: Response) -> Response:
    """A JSON refusal (``{"error": ...}``) as a page with the same status and headers."""
    try:
        code = json.loads(refusal.body).get("error", "")
    except ValueError:
        code = ""
    text = _TEXTS.get(code, "The chat could not do this.")
    title = "Not allowed" if refusal.status in (401, 403) else "Not done"
    return page(views.refusal_page(title, text), refusal.status, refusal.headers)


def not_found() -> Response:
    return page(views.not_found(), 404)


def next_page(target: str) -> str:
    """``target`` when it is one of the pages, else ``/``."""
    return target if _NEXT.match(target) else "/"


def query(ctx: Context, name: str) -> str:
    """One query parameter, or ``""`` when it is missing or given more than once."""
    try:
        values = parse(ctx.request.query, max_fields=8).get(name, [])
    except ValueError:
        return ""
    return values[0] if len(values) == 1 else ""


async def signed_in(ctx: Context) -> bool:
    """Whether the request carries a live session for its login; sets ``ctx.session``."""
    session_id = cookie_value(ctx.request.header("cookie"))
    if not session_id:
        return False
    session = await ctx.app.sessions.lookup(session_id)
    if session is not None and session.email != ctx.login:
        await ctx.app.end_session(session)
        session = None
    if session is None:
        ctx.headers.append(clear_cookie())
        return False
    ctx.session = session
    return True


def sign_in(ctx: Context) -> Response:
    """The sign-in page, coming back to this page after."""
    return page(views.sign_in_page(ctx.login, next_page(ctx.request.target)))


async def node(ctx: Context) -> AsyncSession:
    """The person's node session; a refusal page when the node does not accept the person."""
    try:
        return await ctx.node()
    except Refused as refused:
        raise Refused(as_page(refused.response)) from None


async def ask[T](ctx: Context, pending: Awaitable[T]) -> T:
    """The node's answer; a refusal page with its code otherwise."""
    try:
        return await pending
    except NodeError as err:
        raise Refused(as_page(await ctx.app.node_refusal(ctx, err))) from None


def find(rooms: list[dict[str, Any]], room_id: str) -> dict[str, Any] | None:
    return next((r for r in rooms if r.get("id") == room_id), None) if room_id else None
