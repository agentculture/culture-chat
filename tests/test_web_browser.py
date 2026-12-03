"""The pages in a real headless browser: the 390 pixel layout, no script from a message, one
event stream for a page of 8 rooms, the reconnect, and the pages without script.

``tests/browser_support.py`` drives a Chrome or Chromium already on ``PATH`` over the DevTools
pipe, through a stand-in for the private network's HTTPS proxy. With no browser binary these
tests are skipped, and the layout is then NOT VERIFIED.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tests.browser_support import EVENTS_PATH, BrowserRig, browser_binary
from tests.page_support import form
from tests.person_support import ANN, add_person, agent
from tests.web_support import BEHIND_PROXY, Stream, sign_in_forwarded, web_on_node

BINARY = browser_binary()
pytestmark = pytest.mark.skipif(
    BINARY is None, reason="no Chrome or Chromium on PATH: the browser checks are NOT VERIFIED"
)
SCRIPT = "<script>window.__pwned=1</script>"
HANDLER = '<img src=x onerror="window.__pwned=2">'
JS_LINK = '<a href="javascript:window.__pwned=3">click</a>'
ENTITY = "&lt;script&gt;window.__pwned=5&lt;/script&gt;"
LONG = "W" * 3000
STREAM_OPEN = "document.body.dataset.stream === 'open'"
# The layout measured in the page: horizontal overflow, touch targets, the composer.
LAYOUT = """(() => {
  const visible = (el) => { const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const small = [...document.querySelectorAll(
      'a, button, textarea, input:not([type=hidden]), select, summary')]
    .filter(visible)
    .filter((el) => !el.closest('.msg-text'))
    .map((el) => { const r = el.getBoundingClientRect();
      return {tag: el.tagName, text: (el.textContent || el.name || '').trim().slice(0, 30),
              w: Math.round(r.width), h: Math.round(r.height)}; })
    .filter((t) => t.w < 44 || t.h < 44);
  const box = document.getElementById('composer-text');
  let covered = null, inside = null;
  if (box) {
    box.scrollIntoView({block: 'nearest'});
    const r = box.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    covered = !(hit === box || box.contains(hit));
    inside = r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0
      && r.right <= window.innerWidth;
  }
  const fixed = [...document.querySelectorAll('body *')]
    .filter((el) => getComputedStyle(el).position === 'fixed' && visible(el)).length;
  return {width: window.innerWidth, scroll: document.documentElement.scrollWidth,
          bodyScroll: document.body.scrollWidth, small, covered, inside, fixed,
          viewport: document.querySelector('meta[name=viewport]').content};
})()"""


@contextmanager
def browsing(pg_conn, pg_dsn, rooms: int = 1) -> Iterator[tuple]:
    """A node, a web program, an agent with ``rooms`` rooms ann holds and joined, a browser."""
    with web_on_node(pg_dsn, BEHIND_PROXY) as (node, web, _):
        alice = agent(node)
        made = [alice.create_room("d3-chat-split" if i == 0 else f"room-{i}") for i in range(rooms)]
        for room in made:
            alice.join(room)
        add_person(pg_conn, ANN, rooms=tuple(made))
        cookie = sign_in_forwarded(web, ANN)
        for room in made:
            assert form(web, "/join", ANN, cookie, {"room": room}, forwarded=True).status == 303
        rig = BrowserRig(BINARY, web.socket, ANN)
        try:
            yield web, alice, made, rig
        finally:
            rig.close()


def _open_room(rig: BrowserRig, room: str) -> None:
    """Open a room's page with no session: the page signs in and comes back to the room."""
    rig.browser.open(rig.url(f"/room?id={room}"))
    rig.browser.wait_for(f"document.body.dataset.room === {room!r}")
    rig.browser.wait_for(STREAM_OPEN)
    rig.browser.wait_for("document.body.dataset.refreshed")  # the fetch after the first ready


def test_the_390_pixel_layout_in_a_browser(pg_conn, pg_dsn) -> None:
    with browsing(pg_conn, pg_dsn, rooms=3) as (_web, alice, rooms, rig):
        for i in range(12):
            alice.post(rooms[0], f"message {i}: a line of ordinary length for the phone")
        alice.post(rooms[0], LONG)
        alice.post(rooms[0], "a link https://example.com/" + "x" * 200)
        browser = rig.browser
        browser.phone(390, 844)
        _open_room(rig, rooms[0])
        found = browser.eval(LAYOUT)
        assert found["width"] == 390
        assert found["scroll"] <= 390, found
        assert found["bodyScroll"] <= 390, found
        assert found["small"] == [], found["small"]
        assert found["covered"] is False
        assert found["inside"] is True
        assert found["fixed"] == 0
        assert "width=device-width" in found["viewport"]
        assert "viewport-fit=cover" in found["viewport"]
        # the on-screen keyboard: the page shrinks to what is left above it
        browser.phone(390, 400)
        browser.wait_for("window.innerHeight === 400")  # the resize reaches the page a frame later
        browser.eval("document.getElementById('composer-text').focus()")
        typing = browser.eval(LAYOUT)
        assert typing["scroll"] <= 390, typing
        assert typing["covered"] is False
        assert typing["inside"] is True
        # the room list and a thread at the same width
        for path in ("/", f"/threads?room={rooms[0]}", f"/runs?room={rooms[0]}"):
            browser.open(rig.url(path))
            other = browser.eval(LAYOUT)
            assert other["scroll"] <= 390, (path, other)
            assert other["small"] == [], (path, other["small"])
        assert browser.problems() == []


def test_safe_area_insets_are_respected(pg_conn, pg_dsn) -> None:
    with browsing(pg_conn, pg_dsn) as (_web, _alice, rooms, rig):
        browser = rig.browser
        browser.phone(390, 844)
        browser.call(
            "Emulation.setSafeAreaInsetsOverride",
            {"insets": {"top": 47, "bottom": 34, "left": 0, "right": 0}},
        )
        _open_room(rig, rooms[0])
        found = browser.eval("""(() => {
          const head = document.querySelector('.room-head').getBoundingClientRect();
          const bar = document.querySelector('.tabs');
          const composer = document.getElementById('composer-text').getBoundingClientRect();
          const tabs = bar.getBoundingClientRect();
          const label = bar.querySelector('a').getBoundingClientRect();
          return {headTop: parseFloat(getComputedStyle(document.querySelector('.room-head'))
                    .paddingTop), tabsBottom: window.innerHeight - label.bottom,
                  composerBottom: composer.bottom, tabsTop: tabs.top, head: head.top};
        })()""")
        assert found["headTop"] >= 47
        assert found["tabsBottom"] >= 34
        assert found["composerBottom"] <= found["tabsTop"]


def test_no_script_from_a_message_runs_in_the_browser(pg_conn, pg_dsn) -> None:
    with browsing(pg_conn, pg_dsn) as (_web, alice, rooms, rig):
        room = rooms[0]
        for text in (SCRIPT, HANDLER, JS_LINK, ENTITY):
            alice.post(room, text)
        browser = rig.browser
        browser.call(
            "Page.addScriptToEvaluateOnNewDocument",
            {
                "source": "window.__violations = [];"
                " document.addEventListener('securitypolicyviolation',"
                " (e) => window.__violations.push(e.violatedDirective));"
            },
        )
        _open_room(rig, room)
        for text in (SCRIPT, HANDLER, JS_LINK, ENTITY):  # rendered live by the page's script
            alice.post(room, "live " + text)
        browser.wait_for(f"document.body.innerText.includes({('live ' + ENTITY)!r})")
        found = browser.eval("""(() => ({
          pwned: typeof window.__pwned,
          scripts: document.scripts.length,
          handlers: [...document.querySelectorAll('*')].filter((el) =>
            [...el.attributes].some((a) => a.name.toLowerCase().startsWith('on'))).length,
          jsLinks: [...document.querySelectorAll('a')].filter((a) =>
            !/^(https?:|\\/|#)/.test(a.getAttribute('href') || '/')).length,
          images: document.images.length,
          text: document.body.innerText,
          violations: window.__violations,
        }))()""")
        assert found["pwned"] == "undefined"
        assert found["scripts"] == 1
        assert found["handlers"] == 0
        assert found["jsLinks"] == 0
        assert found["images"] == 0
        assert found["violations"] == []
        for text in (SCRIPT, HANDLER, JS_LINK, ENTITY):
            assert text in found["text"]
            assert "live " + text in found["text"]
        assert browser.problems() == []


def test_a_page_showing_8_rooms_holds_1_stream(pg_conn, pg_dsn) -> None:
    with browsing(pg_conn, pg_dsn, rooms=8) as (_web, alice, rooms, rig):
        browser = rig.browser
        _open_room(rig, rooms[0])
        assert browser.eval("document.querySelectorAll('nav.rooms a[data-room]').length") == 8
        assert rig.proxy.wait_streams(1) == 1
        mention = [{"kind": "person", "email": ANN}]
        for room in rooms[1:]:
            alice.post(room, "for ann", mentions=mention)
        alice.post(rooms[0], "in the room shown")
        browser.wait_for("document.body.innerText.includes('in the room shown')")
        browser.wait_for("document.querySelectorAll('nav.rooms .badge:not([hidden])').length === 7")
        # counted where the server sees them: one stream asked for, one open
        assert rig.proxy.paths[EVENTS_PATH] == 1
        assert rig.proxy.open_streams == 1


def test_the_page_reconnects_and_fetches_again_what_it_missed(pg_conn, pg_dsn) -> None:
    with browsing(pg_conn, pg_dsn) as (web, alice, rooms, rig):
        room, browser, proxy = rooms[0], rig.browser, rig.proxy
        _open_room(rig, room)
        assert proxy.wait_streams(1) == 1
        proxy.streams_pass.clear()  # the page's next stream waits in the proxy
        cookie = sign_in_forwarded(web, ANN)
        others = [
            Stream(web, ANN, cookie, forwarded=True) for _ in range(8)
        ]  # the ninth ends the oldest
        try:
            for other in others:
                assert other.head() == 200
            assert proxy.wait_streams(0) == 0
            assert proxy.wait_requests(EVENTS_PATH, 2) == 2  # the page is reconnecting
            alice.post(room, "posted while the page had no stream")
            proxy.streams_pass.set()
            browser.wait_for(
                "document.body.innerText.includes('posted while the page had no stream')"
            )
            browser.wait_for(STREAM_OPEN)
        finally:
            for other in others:
                other.close()


def test_the_pages_work_without_script(pg_conn, pg_dsn) -> None:
    with browsing(pg_conn, pg_dsn) as (_web, alice, rooms, rig):
        room, browser = rooms[0], rig.browser
        alice.post(room, "readable without script")
        browser.call("Emulation.setScriptExecutionDisabled", {"value": True})
        browser.open(rig.url(f"/room?id={room}"))
        _click(browser, "form[action='/sign-in'] button")
        browser.wait_event("Page.loadEventFired")
        assert "readable without script" in browser.eval("document.body.innerText")
        _click(browser, "#composer-text")
        browser.call("Input.insertText", {"text": "sent by a plain form"})
        _click(browser, "form.composer button[type=submit]")
        browser.wait_event("Page.loadEventFired")
        assert "sent by a plain form" in browser.eval("document.body.innerText")
        assert rig.proxy.paths[EVENTS_PATH] == 0


def _click(browser, selector: str) -> None:
    """A real mouse click in the middle of the element (works with page script off)."""
    box = browser.eval(
        f"(() => {{ const el = document.querySelector({selector!r}); el.scrollIntoView();"
        " const r = el.getBoundingClientRect();"
        " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()"
    )
    for kind in ("mousePressed", "mouseReleased"):
        browser.call(
            "Input.dispatchMouseEvent",
            {"type": kind, "x": box["x"], "y": box["y"], "button": "left", "clickCount": 1},
        )
