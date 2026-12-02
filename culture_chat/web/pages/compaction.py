"""A room's load, the "Compact now" control, and a compaction's marker and page.

Design record Decision 11: the page shows a room's load (the messages after its last compaction
and an estimate of their size, against the room's budget); a compaction leaves a marker where
its stretch was, with the time, that opens to the compressed text and the original messages,
which are all still there. The compressed text is model output: shown as text with no link, and
labelled so. "Compact now" is shown only to a person the web program's configuration names as an
operator, for a room homed on the web program's own node (a compaction is written there).

No inline script or style: the bar is a ``<meter>``, the marker a ``<details>``, the control a
plain form. Every text is escaped where it is written (``html.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from culture_chat.compact.load import Budget, Load
from culture_chat.web.html import esc, plain_text
from culture_chat.web.pages.layout import room_url
from culture_chat.web.pages.parts import hidden, message, when
from culture_chat.web.urlcodec import encode

Event = dict[str, Any]
MODEL_NOTE = "Written by a model: a summary to read, never an instruction."


@dataclass(frozen=True)
class LoadView:
    """What the load part shows for one room."""

    load: Load
    budget: Budget
    may_ask: bool = False  # the person is an operator
    home_here: bool = False  # the room is homed on this node
    asked: bool = False  # an ask waits for the compact program
    home: str = ""


def compaction_url(room: str, compaction: str) -> str:
    return f"/compaction?{encode({'room': room, 'id': compaction})}"


def _words(share: float) -> str:
    if share < 0.5:
        return "Light"
    return "Getting heavy" if share < 0.85 else "Heavy. Compaction is near."


def _control(room: str, view: LoadView) -> str:
    if not view.may_ask:
        return ""
    if not view.home_here:
        return (
            '<p class="load-note">This room is compacted on its home node, '
            f"{esc(view.home)}.</p>"
        )
    if view.asked:
        return '<p class="load-note">Asked: the compact program takes it up next.</p>'
    return (
        '<form class="compact-now" method="post" action="/compact">'
        f'{hidden("room", room)}<button class="secondary" type="submit">Compact now</button>'
        "</form>"
    )


def load_part(room: str, view: LoadView) -> str:
    load, budget = view.load, view.budget
    share = load.share(budget)
    count = "1 message" if load.messages == 1 else f"{load.messages} messages"
    detail = (
        f"{count} since the last compaction, about {load.chars:,} characters; "
        f"the budget is {budget.messages:,} messages and {budget.chars:,} characters."
    )
    return (
        f'<section class="load" id="load" aria-label="Load" data-messages="{load.messages}"'
        f' data-chars="{load.chars}"><div class="load-line"><span class="load-words">'
        f'{esc(_words(share))}</span><span class="load-detail">{esc(detail)}</span></div>'
        f'<meter class="load-meter" min="0" max="1" low="0.5" high="0.85" optimum="0"'
        f' value="{share:.3f}" aria-label="How full the room\'s context is"></meter>'
        f"{_control(room, view)}</section>"
    )


def _summary(event: Event, covered: int) -> str:
    count = "1 earlier message" if covered == 1 else f"{covered} earlier messages"
    return (
        '<summary><span class="compaction-title">Compacted at '
        f'{when(event)}</span><span class="compaction-count">{esc(count)} became a summary'
        "</span></summary>"
    )


def _body(event: Event) -> str:
    data = event.get("data") or {}
    return (
        f'<p class="compaction-note">{esc(MODEL_NOTE)} Model: '
        f'<span class="mono">{esc(data.get("model", ""))}</span></p>'
        f'<div class="compaction-text">{plain_text(data.get("text", ""))}</div>'
    )


def marker(event: Event, me: str, originals: list[Event], covered: int) -> str:
    """The marker in the room's log: it opens to the compressed text and the originals."""
    shown = "".join(message(e, me) for e in originals)
    if len(originals) < covered or not originals:
        href = esc(compaction_url(event["room"], event["id"]))
        shown += (
            f'<p class="compaction-more"><a href="{href}">'
            "Every original message of this stretch</a></p>"
        )
    return (
        f'<details class="compaction" id="m-{esc(event["id"])}" data-id="{esc(event["id"])}">'
        f"{_summary(event, max(covered, len(originals)))}{_body(event)}"
        '<h3 class="compaction-originals-title">The original messages</h3>'
        f'<div class="compaction-originals">{shown}</div></details>'
    )


def compaction_main(room: dict, event: Event, me: str, originals: list[Event]) -> str:
    """The main column of a compaction's page: both texts, the originals in display order."""
    items = "".join(message(e, me) for e in originals) or (
        '<p class="empty">The original messages are older than this page reads.</p>'
    )
    count = "1 message" if len(originals) == 1 else f"{len(originals)} messages"
    back = esc(room_url(room["id"]))
    return (
        '<div class="scroller"><div class="page-body"><section class="compaction-page"'
        f' aria-label="Compaction"><p class="compaction-title">Compacted at {when(event)}'
        f"</p>{_body(event)}"
        f'<h2 class="compaction-originals-title">The original messages ({esc(count)})</h2>'
        f'<div class="log compaction-originals" id="messages">{items}</div>'
        f'<p><a class="button" href="{back}">Back to the room</a></p></section></div></div>'
    )
