"""``POST /api/messages``: post a message in a room as the signed-in person.

The body is JSON (``Content-Type: application/json``; a form cannot send it without the
browser asking first): ``{"room": ..., "text": ..., "thread"?: ..., "reply_to"?: ...}``. It is
checked for shape here and sent as ``message.post`` on the person's own node session; the node
decides whether the person may post there, and its refusal code is passed on. A ``not_permitted``
carries a fixed text of the web program's (:data:`NODE_TEXTS`), never the node's own detail.
"""

from __future__ import annotations

import json

from culture_chat.aio_client import NodeError
from culture_chat.web.app import Context, Refused, Route
from culture_chat.web.response import Response, json_response, refusal

MAX_TEXT = 16000
#: The text sent with a node refusal of a post, by code; the node's own detail is never sent.
NODE_TEXTS = {
    "not_permitted": "you may not post in this room: your grant is read-only, or it allows no post",
}


def _body(ctx: Context) -> dict:
    kind = (ctx.request.header("content-type") or "").split(";", 1)[0].strip().lower()
    if kind != "application/json":
        raise Refused(refusal(415, "unsupported_type", "send application/json"))
    try:
        body = json.loads(ctx.request.body.decode("utf-8"))
    except ValueError:
        raise Refused(refusal(400, "invalid", "the body is not JSON")) from None
    if not isinstance(body, dict):
        raise Refused(refusal(400, "invalid", "the body is a JSON object"))
    room, text = body.get("room"), body.get("text")
    if not isinstance(room, str) or not room or not isinstance(text, str) or not text:
        raise Refused(refusal(400, "invalid", "room and text are non-empty strings"))
    if len(text) > MAX_TEXT:
        raise Refused(refusal(413, "too_large", f"a message holds at most {MAX_TEXT} characters"))
    for key in ("thread", "reply_to"):
        if key in body and not isinstance(body[key], str):
            raise Refused(refusal(400, "invalid", f"{key} is an event id"))
    unknown = set(body) - {"room", "text", "thread", "reply_to"}
    if unknown:
        raise Refused(refusal(400, "invalid", "unknown fields"))
    return body


async def post(ctx: Context) -> Response:
    body = _body(ctx)
    session = await ctx.node()
    try:
        event_id = await session.post(
            body["room"], body["text"], thread=body.get("thread"), reply_to=body.get("reply_to")
        )
    except NodeError as err:
        if err.code in NODE_TEXTS:  # a fixed text, never the node's own detail
            raise Refused(refusal(403, err.code, NODE_TEXTS[err.code])) from None
        raise Refused(await ctx.app.node_refusal(ctx, err)) from None
    return json_response(200, {"id": event_id})


ROUTES = [Route(("POST",), "/api/messages", post)]
