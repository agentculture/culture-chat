"""The pages: the rooms, a room, a thread, a room's threads and runs, sign-in, and a refusal.

Each function takes what the node answered (already limited to what the person may see) and
returns the page's bytes. A room the person may not see is never named: the handler answers it
with :func:`not_found`, the same page as for a room that does not exist.
"""

from __future__ import annotations

from typing import Any

from culture_chat.web.history import History, is_run
from culture_chat.web.html import esc
from culture_chat.web.pages import layout
from culture_chat.web.pages.compaction import LoadView, compaction_main, load_part, marker
from culture_chat.web.pages.drawing import drawing_link
from culture_chat.web.pages.layout import Frame, document, head, room_url, thread_url
from culture_chat.web.pages.parts import composer, hidden, may_post, message, run_card

Room = dict[str, Any]
ROOMS_TITLE = "Rooms"
IF_CHAT_STOPS = (
    "The run keeps going. Its question waits in culture-agents, and the run's owner can "
    "answer it there with the agents CLI."
)


def _room_frame(me: str, room: Room, rooms: list[Room], presence: list[dict], view: str) -> Frame:
    return Frame(
        title=room.get("name", ""),
        me=me,
        view=view,
        room=room["id"],
        nav=layout.side_nav(rooms, room["id"], presence, me),
        tabs=layout.tabs(room["id"], view if view in ("threads", "runs") else "rooms"),
        # on the body for the page's script: a question that arrives live gets no answer form
        data={} if may_post(room) else {"post": POST_READ},
    )


def _subtitle(room: Room, members: int | None) -> str:
    parts = [room.get("title") or room.get("topic") or ""]
    if members is not None:
        parts.append("1 member" if members == 1 else f"{members} members")
    return " - ".join(p for p in parts if p)


def _back(room: Room | None = None) -> str:
    if room is None:
        return layout.back_link("/", "Back to rooms")
    return layout.back_link(room_url(room["id"]), f"Back to {room.get('name', 'the room')}")


def _log(items: list[str], empty: str) -> str:
    inner = "".join(items) or f'<p class="empty">{esc(empty)}</p>'
    return (
        '<div class="scroller"><div class="log" id="messages" role="log"'
        f' aria-label="Messages">{inner}</div></div>'
    )


# -- the rooms ------------------------------------------------------------------------


def _room_item(room: Room, joined: bool) -> str:
    flag = "yes" if joined else "no"
    detail = room.get("title") or room.get("topic") or ""
    sub = f'<span class="room-detail">{esc(detail)}</span>' if detail else ""
    hint = "" if joined else '<span class="hint">not joined</span>'
    return (
        f'<li><a class="room-card" href="{esc(room_url(room["id"]))}" data-joined="{flag}">'
        f'<span class="room-name">{esc(room.get("name", ""))}</span>{sub}{hint}</a></li>'
    )


def rooms_page(me: str, rooms: list[Room]) -> bytes:
    live = [r for r in rooms if not r.get("archived")]
    joined = [r for r in live if r.get("joined") is True]
    joinable = [r for r in live if r.get("joined") is not True]
    sections = []
    if joined:
        items = "".join(_room_item(r, True) for r in joined)
        sections.append(
            '<section aria-labelledby="joined-title"><h2 class="side-title" id="joined-title">'
            f'Your rooms</h2><ul class="room-cards">{items}</ul></section>'
        )
    if joinable:
        items = "".join(_room_item(r, False) for r in joinable)
        sections.append(
            '<section aria-labelledby="joinable-title"><h2 class="side-title"'
            f' id="joinable-title">Rooms you may join</h2><ul class="room-cards">{items}</ul>'
            "</section>"
        )
    if not sections:
        sections.append('<p class="empty">No room has been shared with you yet.</p>')
    main = (
        f'<main id="main" class="page">{head(ROOMS_TITLE, me)}'
        f'<div class="scroller"><div class="page-body">{"".join(sections)}</div></div></main>'
    )
    return document(Frame(title=ROOMS_TITLE, me=me, view="rooms"), main)


# -- a room ---------------------------------------------------------------------------


def _join_form(room: Room) -> str:
    return (
        '<div class="scroller"><div class="page-body"><p>You hold a grant for this room but have'
        ' not joined it.</p><form class="join" method="post" action="/join">'
        f'{hidden("room", room["id"])}<button class="primary" type="submit">Join '
        f'{esc(room.get("name", ""))}</button></form></div></div>'
    )


def _run_aside(history: History) -> str:
    runs = [e for e in history.shown() if is_run(e)]
    if not runs:
        return ""
    latest = runs[-1]
    run = latest["data"]["run"]
    state = "Waiting for an answer" if run.get("kind") == "question" else "Ended"
    return (
        '<aside class="details" aria-label="Details"><section aria-labelledby="run-title">'
        '<h2 class="side-title" id="run-title">The latest run</h2><dl class="facts">'
        f'<dt>Run</dt><dd class="mono">{esc(run.get("run_id", ""))}</dd>'
        f"<dt>State</dt><dd>{esc(state)}</dd></dl></section>"
        f'<div class="callout"><p class="callout-title">If chat stops</p><p>{esc(IF_CHAT_STOPS)}'
        "</p></div></aside>"
    )


def _closed(event: dict, history: History) -> bool:
    """Whether the thread an event belongs to (its own, when it is a root) is closed."""
    return ((event.get("data") or {}).get("thread") or event["id"]) in history.closed


def _log_item(event: dict, me: str, history: History, answerable: bool) -> str:
    if event.get("type") == "room.compaction":
        found = history.marker(event["id"])
        return marker(event, found.count, found.resolved)
    return message(
        event,
        me,
        answerable=answerable,
        closed=_closed(event, history),
        replies=history.replies[event["id"]],
        room_view=True,
    )


def room_page(
    me: str,
    rooms: list[Room],
    room: Room,
    history: History | None,
    presence: list[dict],
    members: int | None,
    load: LoadView | None = None,
) -> bytes:
    frame = _room_frame(me, room, rooms, presence, "room")
    top = head(room.get("name", ""), _subtitle(room, members), _back())
    if history is None:
        return document(frame, f'<main id="main" class="room">{top}{_join_form(room)}</main>')
    top = head(room.get("name", ""), _subtitle(room, members), _back(), drawing_link(room["id"]))
    items = [_log_item(e, me, history, may_post(room)) for e in history.shown()]
    frame.aside = _run_aside(history)
    shown_load = load_part(room["id"], load) if load is not None else ""
    main = (
        f'<main id="main" class="room">{top}{shown_load}{_log(items, "No messages yet.")}'
        f"{_post_slot(room)}</main>"
    )
    return document(frame, main)


READ_ONLY = '<p class="closed">You may read this room, not post in it.</p>'
THREAD_CLOSED = '<p class="closed">This thread is closed: no reply can be posted.</p>'
POST_WRITE, POST_READ, POST_CLOSED = "write", "read", "closed"


def _post_slot(room: Room, thread: str = "", closed: bool = False) -> str:
    """The composer, or a line in its place: a closed thread, or a read-only grant.

    One element with its state, so the page's script replaces it when the state changed and
    leaves a composer with a draft alone when it did not.
    """
    if closed:
        state, inner = POST_CLOSED, THREAD_CLOSED
    elif not may_post(room):
        state, inner = POST_READ, READ_ONLY
    else:
        state, inner = POST_WRITE, composer(room["id"], room.get("name", ""), thread=thread)
    return f'<div id="post" data-post="{state}">{inner}</div>'


def compaction_page(
    me: str, rooms: list[Room], room: Room, stretch: Any, presence: list[dict]
) -> bytes:
    frame = _room_frame(me, room, rooms, presence, "compaction")
    frame.title = f"Compaction in {room.get('name', '')}"
    top = head("Compaction", room.get("name", ""), _back(room))
    main = f'<main id="main" class="page">{top}{compaction_main(room, me, stretch)}</main>'
    return document(frame, main)


def thread_page(
    me: str, rooms: list[Room], room: Room, root: str, history: History, presence: list[dict]
) -> bytes:
    frame = _room_frame(me, room, rooms, presence, "thread")
    frame.root = root
    frame.title = f"Thread in {room.get('name', '')}"
    closed = root in history.closed
    sub = "This thread is closed" if closed else room.get("name", "")
    top = head("Thread", sub, _back(room))
    items = [message(e, me, answerable=may_post(room), closed=closed) for e in history.shown()]
    end = _post_slot(room, root, closed)
    main = f'<main id="main" class="room">{top}{_log(items, "No such thread.")}{end}</main>'
    return document(frame, main)


def threads_page(
    me: str,
    rooms: list[Room],
    room: Room,
    threads: list[dict],
    texts: dict[str, str],
    presence: list[dict],
) -> bytes:
    frame = _room_frame(me, room, rooms, presence, "threads")
    frame.title = f"Threads in {room.get('name', '')}"
    rows = []
    for item in reversed(threads):
        root = item["root"]
        count = item.get("replies", 0)
        state = " - closed" if item.get("closed") else ""
        label = texts.get(root, "An earlier message")
        rows.append(
            f'<li><a class="thread-card" href="{esc(thread_url(room["id"], root))}">'
            f'<span class="thread-text">{esc(label[:200])}</span><span class="thread-meta">'
            f'{esc(layout.who(item.get("sender") or {}, me))} - {count}'
            f' {"reply" if count == 1 else "replies"}{state}</span></a></li>'
        )
    body = (
        f'<ul class="thread-cards">{"".join(rows)}</ul>'
        if rows
        else '<p class="empty">No thread has a reply yet.</p>'
    )
    top = head("Threads", room.get("name", ""), _back(room))
    main = (
        f'<main id="main" class="page">{top}<div class="scroller"><div class="page-body">'
        f"{body}</div></div></main>"
    )
    return document(frame, main)


def runs_page(
    me: str, rooms: list[Room], room: Room, history: History, presence: list[dict]
) -> bytes:
    frame = _room_frame(me, room, rooms, presence, "runs")
    frame.title = f"Runs in {room.get('name', '')}"
    latest: dict[str, dict] = {}
    for event in history.shown():
        latest[event["data"]["run"].get("run_id", "")] = event
    cards = []

    def answerable(event: dict) -> bool:
        return may_post(room) and not _closed(event, history)

    for event in reversed(list(latest.values())):
        root = event["data"].get("thread") or event["id"]
        cards.append(
            f'<li class="run-item">{run_card(event, answerable=answerable(event))}'
            '<a class="thread-link"'
            f' href="{esc(thread_url(room["id"], root))}">Open the run\'s thread</a></li>'
        )
    body = (
        f'<ul class="run-cards">{"".join(cards)}</ul>'
        if cards
        else '<p class="empty">No run has posted in this room.</p>'
    )
    top = head("Runs", room.get("name", ""), _back(room))
    main = (
        f'<main id="main" class="page">{top}<div class="scroller"><div class="page-body">'
        f"{body}</div></div></main>"
    )
    return document(frame, main)


# -- sign-in and refusals -------------------------------------------------------------


def sign_in_page(login: str, next_page: str) -> bytes:
    main = (
        f'<main id="main" class="page">{head("culture-chat", "")}<div class="scroller">'
        '<div class="page-body narrow"><p>The private network says this is '
        f"<strong>{esc(login)}</strong>.</p>"
        '<form class="sign-in" method="post" action="/sign-in" data-auto="yes">'
        f'{hidden("next", next_page)}<button class="primary" type="submit">Open the chat'
        "</button></form></div></div></main>"
    )
    return document(Frame(title="Sign in", me="", view="sign-in"), main)


def refusal_page(title: str, text: str, back: str = "/") -> bytes:
    main = (
        f'<main id="main" class="page">{head(title, "")}<div class="scroller">'
        f'<div class="page-body narrow"><p>{esc(text)}</p>'
        f'<p><a class="button" href="{esc(back)}">Back to the rooms</a></p></div></div></main>'
    )
    return document(Frame(title=title, me="", view="refusal"), main)


def not_found() -> bytes:
    return refusal_page("Not found", "There is no such room or thread here, or it is not yours.")
