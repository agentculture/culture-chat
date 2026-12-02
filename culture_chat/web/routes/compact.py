"""``POST /compact``: the operator's "Compact now" on a room's page, a plain form.

Design record Decision 11: the operator may ask for a compaction from the page; a person who is
not the operator may not, and the page does not show them the control. The operator is a person
the web program's configuration names (``operators`` in ``web.json``; nobody by default): anyone
else is refused (403) before anything is written. The room must be one the person sees and has
joined, homed on this node; then an ask is written for the compact program
(``culture_chat/web/compaction.py``) and the browser goes back to the room's page, which says the
ask waits. The node is asked nothing here: the compaction itself is the compact program's.
"""

from __future__ import annotations

from culture_chat.web.app import Context, Refused, Route
from culture_chat.web.pages import views
from culture_chat.web.pages.layout import room_url
from culture_chat.web.pages.requests import (
    ask,
    find,
    next_page,
    node,
    not_found,
    page,
    redirect,
    signed_in,
)
from culture_chat.web.response import Response
from culture_chat.web.routes.forms import form_fields

NOT_OPERATOR = "Only the operator may ask for a compaction. This page has no such control for you."


def _refused(status: int, text: str) -> Refused:
    return Refused(page(views.refusal_page("Not asked", text), status))


async def compact(ctx: Context) -> Response:
    room_id = form_fields(ctx, ("room",)).get("room", "")
    if not await signed_in(ctx):
        return page(views.sign_in_page(ctx.login, next_page(room_url(room_id))))
    compaction = ctx.app.compaction
    if compaction is None or ctx.login not in ctx.config.operators:
        raise _refused(403, NOT_OPERATOR)
    session = await node(ctx)
    room = find(await ask(ctx, session.rooms()), room_id)
    if room is None:
        return not_found()
    if room.get("joined") is not True:
        return redirect(room_url(room["id"]))
    if room.get("home") != session.welcome.get("node"):
        raise _refused(409, f"This room is compacted on its home node, {room.get('home')}.")
    from culture_chat.compact.asks import AskError

    try:
        await compaction.ask(room["id"], ctx.login)
    except (AskError, OSError):
        raise _refused(503, "The ask could not be written. Try again later.") from None
    return redirect(room_url(room["id"]))


ROUTES = [Route(("POST",), "/compact", compact, signs_in=True)]
