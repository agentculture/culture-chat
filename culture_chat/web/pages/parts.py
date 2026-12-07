"""A message, a run's card and a run notice, as the pages show them.

A message that carries ``run`` and a ``run.notice`` are run output: untrusted text, shown as
text without links, in a card. A run's question has one control, a form that posts an ordinary
reply in the run's thread (``reply_to`` the question). Whether that reply reaches the run is
the run bridge's decision; the page never talks to the bridge or to culture-agents.

``culture_chat/web/static/js/render.js`` builds the same markup in the browser for an event that
arrives on the page's stream; the two are kept alike by hand.
"""

from __future__ import annotations

import datetime
from typing import Any

from culture_chat.web.html import esc, message_text, plain_text
from culture_chat.web.pages.layout import ICON_SEND, icon, thread_url, who

Event = dict[str, Any]
ROBOT = (
    '<rect x="5" y="8" width="14" height="11" rx="3"/><path d="M12 8V4M9.5 13.5v1M14.5 13.5v1"/>'
)
RUN_STATES = {"question": "Waiting for an answer", "result": "Ended"}
RUN_NOTE = (
    "Your answer is posted as a reply in this run's thread. The run bridge decides whether "
    "it reaches the run."
)
MAX_TEXT = 16000


def when(event: Event) -> str:
    wall = (event.get("hlc") or {}).get("wall_ms", 0)
    when = datetime.datetime.fromtimestamp(wall / 1000, datetime.UTC)
    stamp = when.isoformat(timespec="seconds").replace("+00:00", "Z")
    return f'<time datetime="{esc(stamp)}">{when:%H:%M} UTC</time>'


def _avatar(sender: dict[str, Any], me: str) -> str:
    if sender.get("kind") == "agent":
        return f'<span class="avatar agent" aria-hidden="true">{icon(ROBOT)}</span>'
    name = who(sender, me)
    initial = (name[:1] or "?").upper()
    return f'<span class="avatar person" aria-hidden="true">{esc(initial)}</span>'


def _classes(sender: dict[str, Any], me: str) -> str:
    if sender.get("kind") == "agent":
        return "msg from-agent"
    return "msg from-person mine" if sender.get("email") == me else "msg from-person"


def hidden(name: str, value: str) -> str:
    return f'<input type="hidden" name="{name}" value="{esc(value)}">'


def answer_form(event: Event) -> str:
    """A run question's one control: a reply in the run's thread."""
    eid, room = event["id"], event["room"]
    thread = (event.get("data") or {}).get("thread") or eid
    field_id = f"answer-{eid}"
    return (
        '<form class="answer js-post" method="post" action="/post">'
        f'{hidden("room", room)}{hidden("thread", thread)}{hidden("reply_to", eid)}'
        f'<label for="{esc(field_id)}">Answer in the run\'s thread</label>'
        f'<textarea id="{esc(field_id)}" name="text" rows="2" required'
        f' maxlength="{MAX_TEXT}"></textarea>'
        '<button class="primary" type="submit">Send the answer</button></form>'
        f'<p class="run-note">{esc(RUN_NOTE)}</p>'
    )


def may_post(room: dict[str, Any]) -> bool:
    """False only for a read-only grant (the node's ``writable``); a missing key is not one."""
    return room.get("writable") is not False


def run_card(event: Event, *, answerable: bool) -> str:
    """A run's card; a question's answer form only where an answer can be posted (the person
    may post in the room and the question's thread is open). Every caller says which."""
    data = event.get("data") or {}
    run = data.get("run") or {}
    kind = run.get("kind", "result")
    run_id = run.get("run_id", "")
    control = answer_form(event) if kind == "question" and answerable else ""
    return (
        f'<section class="run kind-{esc(kind)}" aria-label="Run" data-run="{esc(run_id)}"'
        f' data-kind="{esc(kind)}"><div class="run-head"><span class="dot" aria-hidden="true">'
        f'</span><span class="run-name">Run</span><span class="run-id">{esc(run_id)}</span>'
        f'<span class="run-state">{esc(RUN_STATES.get(kind, kind))}</span></div>'
        f'<div class="run-text">{plain_text(data.get("text", ""))}</div>{control}</section>'
    )


def notice(event: Event) -> str:
    data = event.get("data") or {}
    return (
        f'<section class="notice" aria-label="Run notice" id="m-{esc(event["id"])}">'
        f'<p class="notice-head">Notice about run <span class="run-id">'
        f'{esc(data.get("run_id", ""))}</span> {when(event)}</p>'
        f'<div class="run-text">{plain_text(data.get("text", ""))}</div></section>'
    )


def _replies(event: Event, replies: int, room_view: bool, may_reply: bool) -> str:
    if not room_view:
        return ""
    first = "Reply in a thread" if may_reply else "Open the thread"
    count = {0: first, 1: "1 reply"}.get(replies, f"{replies} replies")
    href = thread_url(event["room"], event["id"])
    return (
        f'<p class="msg-foot"><a class="replies" href="{esc(href)}"'
        f' data-replies="{replies}">{esc(count)}</a></p>'
    )


def message(
    event: Event,
    me: str,
    *,
    answerable: bool,
    closed: bool = False,
    replies: int = 0,
    room_view: bool = False,
) -> str:
    """One event of a room: a message (a card when it is run output) or a run notice.

    ``answerable`` says whether the person may post in the room, ``closed`` that the event's
    thread is closed: a run's question gets its answer form only when neither stands in the way.
    """
    if event.get("type") == "run.notice":
        return notice(event)
    data = event.get("data") or {}
    sender = event.get("sender") or {}
    pill = '<span class="pill">agent</span>' if sender.get("kind") == "agent" else ""
    if "run" in data:
        body = run_card(event, answerable=answerable and not closed)
    else:
        body = f'<div class="msg-text">{message_text(data.get("text", ""))}</div>'
    return (
        f'<article class="{_classes(sender, me)}" id="m-{esc(event["id"])}"'
        f' data-id="{esc(event["id"])}">{_avatar(sender, me)}<div class="msg-main">'
        f'<p class="msg-head"><span class="who">{esc(who(sender, me))}</span>{pill}'
        f"{when(event)}</p>{body}{_replies(event, replies, room_view, answerable)}</div></article>"
    )


def composer(room: str, name: str, thread: str = "") -> str:
    """The form at the bottom: a message in the room, or a reply in a thread."""
    fields = hidden("room", room) + (hidden("thread", thread) if thread else "")
    place = "Reply in this thread" if thread else f"Write to {name}"
    return (
        '<form class="composer js-post" method="post" action="/post">'
        f'{fields}<label class="visually-hidden" for="composer-text">'
        f"{esc('Reply in this thread' if thread else 'Message ' + name)}</label>"
        '<div class="composer-box"><textarea id="composer-text" name="text" rows="1" required'
        f' maxlength="{MAX_TEXT}" placeholder="{esc(place)}"></textarea>'
        f'<button class="send" type="submit" aria-label="Send">{icon(ICON_SEND, 18)}</button>'
        "</div></form>"
    )
