"""The pages a browser opens: ``/`` (the rooms), ``/room``, ``/thread``, ``/threads``, ``/runs``,
``/drawing``, ``/compaction``.

Each asks the person's own node session what the person may see (the node applies the grants)
and renders it on the server (``culture_chat/web/pages``). A room the person may not see is
answered exactly as one that does not exist. Without a session the page is the sign-in page.
The messages of a room are read for the page by ``culture_chat/web/history.py``.
"""

from __future__ import annotations

from typing import Any

from culture_chat.aio_client import AsyncSession, NodeError
from culture_chat.web import history
from culture_chat.web.app import Context, Refused, Route
from culture_chat.web.pages import views
from culture_chat.web.pages.compaction import LoadView
from culture_chat.web.pages.drawing import drawing_page
from culture_chat.web.pages.layout import room_url
from culture_chat.web.pages.requests import (
    as_page,
    ask,
    find,
    node,
    not_found,
    page,
    query,
    redirect,
    sign_in,
    signed_in,
)
from culture_chat.web.response import Response
from culture_chat.web.vectors import configured_model


class Shown:
    """What every room page needs: the session, the rooms and who is here."""

    def __init__(self, ctx: Context, session: AsyncSession, rooms: list, presence: list):
        self.ctx, self.session, self.rooms, self.presence = ctx, session, rooms, presence

    async def read(self, room: str, keep) -> history.History:
        try:
            return await history.read(self.ctx.app.people, self.ctx.login, room, keep)
        except NodeError as err:
            raise Refused(as_page(await self.ctx.app.node_refusal(self.ctx, err))) from None


async def _shown(ctx: Context) -> Shown | None:
    if not await signed_in(ctx):
        return None
    session = await node(ctx)
    rooms = await ask(ctx, session.rooms())
    presence = await ask(ctx, session.query("presence"))
    return Shown(ctx, session, rooms, presence)


def _joined_room(ctx: Context, shown: Shown, name: str) -> dict[str, Any]:
    """The room the query names; refused as not found, or sent to its page to be joined."""
    room = find(shown.rooms, query(ctx, name))
    if room is None:
        raise Refused(not_found())
    if room.get("joined") is not True:
        raise Refused(redirect(room_url(room["id"])))
    return room


async def rooms_page(ctx: Context) -> Response:
    shown = await _shown(ctx)
    if shown is None:
        return sign_in(ctx)
    return page(views.rooms_page(ctx.login, shown.rooms))


async def room_page(ctx: Context) -> Response:
    shown = await _shown(ctx)
    if shown is None:
        return sign_in(ctx)
    room = find(shown.rooms, query(ctx, "id"))
    if room is None:
        return not_found()
    members = await ask(ctx, shown.session.query("members", room=room["id"]))
    count = sum(1 for m in members if m.get("state") == "joined")
    found = load = None
    if room.get("joined") is True:
        found = await shown.read(room["id"], history.in_room)
        load = await _load(ctx, shown.session, room, found)
    body = views.room_page(ctx.login, shown.rooms, room, found, shown.presence, count, load)
    return page(body)


async def _load(
    ctx: Context, session: AsyncSession, room: dict, found: history.History
) -> LoadView | None:
    """The room's load against its budget, and whether this person may ask to compact it."""
    compaction = ctx.app.compaction
    if compaction is None:
        return None
    home = room.get("home", "")
    may_ask = ctx.login in ctx.config.operators
    return LoadView(
        found.context.load,
        await compaction.budget(room["id"]),
        may_ask=may_ask,
        home_here=home == session.welcome.get("node"),
        asked=may_ask and await compaction.waiting(room["id"]),
        home=home,
    )


async def thread_page(ctx: Context) -> Response:
    shown = await _shown(ctx)
    if shown is None:
        return sign_in(ctx)
    room = _joined_room(ctx, shown, "room")
    root = query(ctx, "root")
    found = await shown.read(room["id"], history.in_thread(root)) if root else None
    if found is None or not any(e.get("id") == root for e in found.events):
        return not_found()
    return page(views.thread_page(ctx.login, shown.rooms, room, root, found, shown.presence))


async def threads_page(ctx: Context) -> Response:
    shown = await _shown(ctx)
    if shown is None:
        return sign_in(ctx)
    room = _joined_room(ctx, shown, "room")
    threads = await ask(ctx, shown.session.query("threads", room=room["id"], started=True))
    roots = await shown.read(room["id"], history.is_root)
    texts = {e["id"]: (e.get("data") or {}).get("text", "") for e in roots.events}
    body = views.threads_page(ctx.login, shown.rooms, room, threads, texts, shown.presence)
    return page(body)


async def runs_page(ctx: Context) -> Response:
    shown = await _shown(ctx)
    if shown is None:
        return sign_in(ctx)
    room = _joined_room(ctx, shown, "room")
    runs = await shown.read(room["id"], history.is_run)
    return page(views.runs_page(ctx.login, shown.rooms, room, runs, shown.presence))


async def compaction_page(ctx: Context) -> Response:
    """A compaction of a joined room: the compressed text and every original of its stretch."""
    shown = await _shown(ctx)
    if shown is None:
        return sign_in(ctx)
    room = _joined_room(ctx, shown, "room")
    wanted, after = query(ctx, "id"), query(ctx, "after")
    place = history.parse_cursor(after) if after else None
    if after and place is None:
        return not_found()
    try:
        found = await history.read_stretch(ctx.app.people, ctx.login, room["id"], wanted, place)
    except NodeError as err:
        return as_page(await ctx.app.node_refusal(ctx, err))
    if found.compaction is None:
        return not_found()
    return page(views.compaction_page(ctx.login, shown.rooms, room, found, shown.presence))


async def drawing(ctx: Context) -> Response:
    """The drawing of a joined room; its vectors are fetched by its script (``/api/vectors``)."""
    shown = await _shown(ctx)
    if shown is None:
        return sign_in(ctx)
    room = _joined_room(ctx, shown, "room")
    model = await configured_model(ctx.app.embed_config)
    return page(drawing_page(ctx.login, shown.rooms, room, shown.presence, model))


ROUTES = [
    Route(("GET",), "/", rooms_page, signs_in=True),
    Route(("GET",), "/room", room_page, signs_in=True),
    Route(("GET",), "/thread", thread_page, signs_in=True),
    Route(("GET",), "/threads", threads_page, signs_in=True),
    Route(("GET",), "/runs", runs_page, signs_in=True),
    Route(("GET",), "/drawing", drawing, signs_in=True),
    Route(("GET",), "/compaction", compaction_page, signs_in=True),
]
