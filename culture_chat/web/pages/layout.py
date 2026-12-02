"""The document every page shares, the rooms beside it, who is here, and the phone's tabs.

The layout follows the owner's approved design: on a wide screen the rooms and the people here
on the left, the conversation in the middle, a run's details on the right; at 390 pixels one
column with the room's name on top, the composer above the tabs at the bottom. The document
loads one stylesheet and one script module, both from the program itself, and carries no
inline script or style (the content security policy allows neither).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from culture_chat.web import assets
from culture_chat.web.html import esc
from culture_chat.web.urlcodec import encode

HTML_TYPE = "text/html; charset=utf-8"
VIEWPORT = (
    "width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content"
)
ROOM_PAGE = "/room"
CURRENT = ' aria-current="page"'
ICON_BACK = '<path d="M15 5l-7 7 7 7"/>'
ICON_ROOMS = '<path d="M4 6h16v10H9l-5 4z"/>'
ICON_THREADS = '<path d="M5 7h14M5 12h10M5 17h6"/>'
ICON_RUNS = '<path d="M8 5l11 7-11 7z"/>'
ICON_SEND = '<path d="M5 12h14M13 6l6 6-6 6"/>'
LOGO = (
    '<svg class="logo" aria-hidden="true" width="28" height="28" viewBox="0 0 28 28">'
    '<circle cx="14" cy="14" r="13" fill="none" stroke="currentColor" stroke-width="2"/>'
    '<circle cx="14" cy="14" r="5" fill="currentColor"/></svg>'
)


def icon(paths: str, size: int = 20) -> str:
    return (
        f'<svg aria-hidden="true" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none"'
        ' stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        f"{paths}</svg>"
    )


def room_url(room: str) -> str:
    return f"{ROOM_PAGE}?{encode({'id': room})}"


def thread_url(room: str, root: str) -> str:
    return f"/thread?{encode({'room': room, 'root': root})}"


def list_url(kind: str, room: str) -> str:
    return f"/{kind}?{encode({'room': room})}"


def who(participant: dict[str, Any], me: str) -> str:
    """How a participant is named on the page."""
    if participant.get("kind") == "person":
        email = participant.get("email", "")
        return "You" if email == me else email
    return participant.get("id", "")


@dataclass
class Frame:
    """What a page is besides its main content."""

    title: str
    me: str
    view: str
    room: str = ""
    root: str = ""
    nav: str = ""
    aside: str = ""
    tabs: str = ""
    data: dict[str, str] = field(default_factory=dict)
    #: Further plain scripts of the program's own, run in order after the page is read.
    scripts: tuple[str, ...] = ()


def document(frame: Frame, main: str) -> bytes:
    data = {"view": frame.view, "me": frame.me, "room": frame.room, "root": frame.root}
    data.update(frame.data)
    body_attrs = "".join(f' data-{k}="{esc(v)}"' for k, v in data.items() if v)
    layout = "with-nav" if frame.nav else "no-nav"
    parts = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        f'<meta name="viewport" content="{VIEWPORT}">',
        '<meta name="color-scheme" content="dark">',
        # The response says Referrer-Policy: no-referrer, under which a browser sends
        # "Origin: null" with a plain form's POST (seen in headless Chrome 157) and the guard
        # refuses it. same-origin keeps the Origin on the page's own posts and still sends no
        # referrer to any other site.
        '<meta name="referrer" content="same-origin">',
        f"<title>{esc(frame.title)} - culture-chat</title>",
        f'<link rel="icon" href="{assets.url("icon.svg")}" type="image/svg+xml">',
        f'<link rel="stylesheet" href="{assets.url("app.css")}">',
        f'<script type="module" src="{assets.url("js/main.js")}"></script>',
        *(_script(name) for name in frame.scripts),
        "</head>",
        f'<body class="view-{esc(frame.view)} {layout}"{body_attrs}>',
        '<a class="skip" href="#main">Skip to the conversation</a>',
        '<div class="app">',
        frame.nav,
        main,
        frame.aside,
        "</div>",
        frame.tabs,
        '<p class="status" id="status" role="status" aria-live="polite"></p>',
        "</body>",
        "</html>",
    ]
    return "\n".join(p for p in parts if p).encode("utf-8")


def _script(name: str) -> str:
    """A further script: a module for one of the pages' own, a deferred classic script else."""
    kind = 'type="module"' if name.startswith("js/") else "defer"
    return f'<script {kind} src="{assets.url(name)}"></script>'


# -- the rooms and who is here ----------------------------------------------------------


def _room_link(room: dict[str, Any], current: str) -> str:
    rid = room["id"]
    joined = room.get("joined") is True
    hint = "" if joined else '<span class="hint">not joined</span>'
    here = CURRENT if rid == current else ""
    return (
        f'<li><a class="room-link" href="{esc(room_url(rid))}" data-room="{esc(rid)}"{here}>'
        f'<span class="room-name">{esc(room.get("name", rid))}</span>{hint}'
        '<span class="badge" hidden></span></a></li>'
    )


def _presence_row(item: dict[str, Any], me: str) -> str:
    participant = item.get("participant") or {}
    state = item.get("state", "offline")
    kind = "agent" if participant.get("kind") == "agent" else "person"
    detail = item.get("status") or state
    if participant.get("kind") == "person" and participant.get("email") == me:
        detail = "you"
    return (
        f'<li class="here {kind} state-{esc(state)}"><span class="dot" aria-hidden="true"></span>'
        f'<span class="here-text"><span class="here-name">{esc(who(participant, ""))}</span>'
        f'<span class="here-detail">{esc(detail)}</span></span></li>'
    )


def side_nav(rooms: list[dict[str, Any]], current: str, presence: list[dict], me: str) -> str:
    listed = "".join(_room_link(r, current) for r in rooms if not r.get("archived"))
    here = "".join(_presence_row(p, me) for p in presence if p.get("state") != "offline")
    people = (
        '<section class="side-section" aria-labelledby="here-title">'
        '<h2 class="side-title" id="here-title">Here now</h2>'
        f'<ul class="here-list">{here}</ul></section>'
        if here
        else ""
    )
    return (
        '<nav class="rooms" aria-label="Rooms and people">'
        f'<a class="brand" href="/">{LOGO}<span>culture-chat</span></a>'
        '<section class="side-section" aria-labelledby="rooms-title">'
        '<h2 class="side-title" id="rooms-title">Rooms</h2>'
        f'<ul class="room-list">{listed}</ul></section>{people}</nav>'
    )


def tabs(room: str, current: str) -> str:
    """The phone's tabs: the rooms, the room's threads, the room's runs."""
    items = (
        ("rooms", "/", "Rooms", ICON_ROOMS),
        ("threads", list_url("threads", room), "Threads", ICON_THREADS),
        ("runs", list_url("runs", room), "Runs", ICON_RUNS),
    )
    links = "".join(
        f'<a href="{esc(href)}"{CURRENT if key == current else ""}>'
        f"{icon(path)}<span>{label}</span></a>"
        for key, href, label, path in items
    )
    return f'<nav class="tabs" aria-label="Sections">{links}</nav>'


def back_link(href: str, label: str) -> str:
    return f'<a class="back" href="{esc(href)}" aria-label="{esc(label)}">{icon(ICON_BACK)}</a>'


def head(title: str, subtitle: str, back: str = "", extra: str = "") -> str:
    """The header of the main column: back (on a phone), the title, a line under it."""
    sub = f'<p class="sub">{esc(subtitle)}</p>' if subtitle else ""
    return (
        f'<header class="room-head">{back}<div class="room-title">'
        f"<h1>{esc(title)}</h1>{sub}</div>{extra}</header>"
    )
