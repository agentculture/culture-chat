"""The drawing of a room: its messages placed by meaning, drawn by the cited embeddings-tumbler.

Design record Decisions 6 and 10. The page itself holds no vector and no message text: its
script (``static/js/drawing.js``) asks ``/api/vectors`` for the room's vectors, which carry ids
and numbers only, and hands them to the cited script (``static/vendor/embeddings-tumbler.js``)
with an empty label for every point. The cited script's mode switch and provenance block are
hidden by the page's own stylesheet; the page states the model, the number of messages drawn and
where the text was embedded in its own words; the model is the one the embed program's
``embed.json`` names (``vectors.configured_model``). The approved design does not place the drawing;
it is a page of its own, linked from the room's header.
"""

from __future__ import annotations

from typing import Any

from culture_chat.embed.config import MODEL
from culture_chat.web.html import esc
from culture_chat.web.pages import layout
from culture_chat.web.pages.layout import Frame, document, head, room_url
from culture_chat.web.urlcodec import encode

TUMBLER = "vendor/embeddings-tumbler.js"
SCRIPT = "js/drawing.js"
ABOUT = (
    "Each point is one message of this room, placed by its meaning: messages about the same "
    "thing sit close together. The vectors come from {model} at 256 dimensions, through "
    "the model gateway, which may run the model on another machine of your mesh and never "
    "outside it. Only messages embedded with that model are drawn. No message text is sent to "
    "this drawing."
)


def drawing_url(room: str) -> str:
    return f"/drawing?{encode({'room': room})}"


def drawing_link(room: str) -> str:
    return f'<a class="head-link" href="{esc(drawing_url(room))}">Drawing</a>'


def drawing_page(
    me: str,
    rooms: list[dict[str, Any]],
    room: dict[str, Any],
    presence: list[dict],
    model: str = MODEL,
) -> bytes:
    name = room.get("name", "")
    frame = Frame(
        title=f"Drawing of {name}",
        me=me,
        view="drawing",
        room=room["id"],
        nav=layout.side_nav(rooms, room["id"], presence, me),
        tabs=layout.tabs(room["id"], "rooms"),
        scripts=(TUMBLER, SCRIPT),
    )
    back = layout.back_link(room_url(room["id"]), f"Back to {name or 'the room'}")
    main = (
        f'<main id="main" class="page">{head("Drawing", name, back)}<div class="scroller">'
        '<div class="page-body drawing">'
        f'<p class="drawing-about">{esc(ABOUT.format(model=model))}</p>'
        '<p class="drawing-count" id="drawing-count" role="status">Reading the vectors.</p>'
        f'<div class="drawing-stage" id="drawing" data-room="{esc(room["id"])}"></div>'
        "<noscript><p>The drawing needs script; the conversation does not.</p></noscript>"
        "</div></div></main>"
    )
    return document(frame, main)
