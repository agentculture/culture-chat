"""The drawing in a real headless browser: what reaches the cited script, and the page's policy.

A page opened while it is not shown (a tab opened in the background) reads nothing, and reads at
once when it is shown, not at its next poll.

Acceptance (t14): the drawing's requests carry vectors and ids and no message text. Before the
page loads, a script added over DevTools (outside the page's content security policy) records
every ``fetch`` the page makes with the text of its answer, and every data set the page hands to
``EmbeddingsTumbler``'s ``update``. Skipped without a Chrome or Chromium on ``PATH`` (then NOT
VERIFIED), like ``tests/test_web_browser.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tests.browser_support import BrowserRig, browser_binary
from tests.db_roles_support import vector_text
from tests.page_support import form
from tests.person_support import ANN, add_person, agent
from tests.web_support import BEHIND_PROXY, sign_in_forwarded, web_on_node

BINARY = browser_binary()
pytestmark = pytest.mark.skipif(
    BINARY is None, reason="no Chrome or Chromium on PATH: the browser checks are NOT VERIFIED"
)
PRIVATE_TEXT = "the words of a private plan"
RECORD = """(() => {
  window.__fetched = [];
  window.__updates = [];
  const plain = window.fetch.bind(window);
  window.fetch = async (url, options) => {
    const response = await plain(url, options);
    const text = await response.clone().text();
    window.__fetched.push({url: String(url), text});
    return response;
  };
  const keep = (data) => JSON.stringify(data, (key, value) =>
    value instanceof Float32Array ? {floats: value.length} : value);
  let api;
  Object.defineProperty(window, 'EmbeddingsTumbler', {
    configurable: true,
    get() { return api; },
    set(value) {
      const mount = value.mount;
      value.mount = (el, options) => {
        const handle = mount(el, options);
        const update = handle.update.bind(handle);
        handle.update = (data) => { window.__updates.push(keep(data)); return update(data); };
        return handle;
      };
      api = value;
    },
  });
})()"""


#: Makes the page read as not shown until the test sets ``window.__hidden`` to false.
NOT_SHOWN = """(() => {
  window.__hidden = true;
  Object.defineProperty(Document.prototype, 'hidden', {get() { return window.__hidden; }});
})()"""
COUNT = "document.getElementById('drawing-count').textContent"


@contextmanager
def _drawn_room(pg_conn, pg_dsn, *scripts: str) -> Iterator[tuple]:
    """A browser on the drawing of a room of 3 embedded messages: the browser and their ids.
    ``scripts`` are added before the page loads."""
    with web_on_node(pg_dsn, BEHIND_PROXY) as (node, web, _):
        alice = agent(node)
        room = alice.create_room("drawn")
        alice.join(room)
        ids = [alice.post(room, f"{PRIVATE_TEXT} {i}") for i in range(3)]
        for i, message in enumerate(ids):
            pg_conn.execute(
                "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s, %s)",
                (message, room, vector_text(i / 10), "gemma2-embed"),
            )
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in_forwarded(web, ANN)
        assert form(web, "/join", ANN, cookie, {"room": room}, forwarded=True).status == 303
        rig = BrowserRig(BINARY, web.socket, ANN)
        try:
            for source in scripts:
                rig.browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": source})
            rig.browser.open(rig.url(f"/drawing?room={room}"))
            rig.browser.wait_for("document.body.dataset.view === 'drawing'")
            yield rig.browser, ids
        finally:
            rig.close()


def test_the_drawing_is_given_ids_and_numbers_and_no_text(pg_conn, pg_dsn) -> None:
    with _drawn_room(pg_conn, pg_dsn, RECORD) as (browser, ids):
        counted = browser.wait_for(f"({COUNT}.startsWith('3 of 3') && {COUNT})")
        fetched = browser.eval("window.__fetched")
        updates = browser.eval("window.__updates")
        hidden = browser.eval(
            "[...document.querySelectorAll('.tumbler-modes, .tumbler-provenance')]"
            ".map((el) => getComputedStyle(el).display)"
        )
        problems = browser.problems()
    assert "gemma2-embed" in counted
    vectors = [f for f in fetched if "/api/vectors" in f["url"]]
    assert vectors
    assert all(PRIVATE_TEXT not in f["text"] and PRIVATE_TEXT not in f["url"] for f in fetched)
    assert updates
    assert all(PRIVATE_TEXT not in u for u in updates)
    assert f'"id":"{ids[0]}"' in updates[0]
    assert '"label":""' in updates[0]
    assert '"text_included":false' in updates[0]
    assert '{"floats":768}' in updates[0]  # 3 vectors of 256 numbers
    assert hidden == ["none", "none"]
    assert problems == []


def test_a_page_opened_while_not_shown_draws_as_soon_as_it_is_shown(pg_conn, pg_dsn) -> None:
    with _drawn_room(pg_conn, pg_dsn, NOT_SHOWN, RECORD) as (browser, _):
        browser.wait_for("document.readyState === 'complete'")
        before = browser.eval("window.__fetched")
        browser.eval(
            "window.__hidden = false; document.dispatchEvent(new Event('visibilitychange'))"
        )
        # Well inside the 15 seconds between two polls: the reading starts when the page is shown.
        counted = browser.wait_for(f"({COUNT}.startsWith('3 of 3') && {COUNT})", timeout_ms=5000)
        problems = browser.problems()
    assert [f for f in before if "/api/vectors" in f["url"]] == []
    assert "gemma2-embed" in counted
    assert problems == []


def test_the_drawing_page_fits_390_pixels(pg_conn, pg_dsn) -> None:
    from tests.test_web_browser import LAYOUT

    with web_on_node(pg_dsn, BEHIND_PROXY) as (node, web, _):
        alice = agent(node)
        room = alice.create_room("drawn")
        alice.join(room)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in_forwarded(web, ANN)
        assert form(web, "/join", ANN, cookie, {"room": room}, forwarded=True).status == 303
        rig = BrowserRig(BINARY, web.socket, ANN)
        try:
            browser = rig.browser
            browser.phone(390, 844)
            browser.open(rig.url(f"/drawing?room={room}"))
            shown = "document.getElementById('drawing-count').textContent"
            browser.wait_for(f"{shown}.startsWith('Nothing to draw yet')")
            found = browser.eval(LAYOUT)
            problems = browser.problems()
        finally:
            rig.close()
    assert found["scroll"] <= 390, found
    assert found["bodyScroll"] <= 390, found
    assert found["small"] == [], found["small"]
    assert problems == []


STUCK = """(() => {
  window.__asked = [];
  const plain = window.fetch.bind(window);
  window.fetch = async (url, options) => {
    if (!String(url).includes('/api/vectors')) { return plain(url, options); }
    window.__asked.push(String(url));
    const answer = {room: 'r', model: 'gemma2-embed', dimension: 256, count: 0, messages: 0,
      not_drawn: 0, ids: [], vectors: '', cursor: '5~thor.m.1', more: true};
    return new Response(JSON.stringify(answer), {status: 200});
  };
})()"""


def test_the_drawing_stops_on_an_answer_that_does_not_move_the_cursor(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn, BEHIND_PROXY) as (node, web, _):
        alice = agent(node)
        room = alice.create_room("stuck")
        alice.join(room)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in_forwarded(web, ANN)
        assert form(web, "/join", ANN, cookie, {"room": room}, forwarded=True).status == 303
        rig = BrowserRig(BINARY, web.socket, ANN)
        try:
            browser = rig.browser
            browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": STUCK})
            browser.open(rig.url(f"/drawing?room={room}"))
            browser.wait_for("window.__asked && window.__asked.length >= 2")
            browser.eval("new Promise((done) => setTimeout(() => done(true), 1000))")
            asked = browser.eval("window.__asked")
        finally:
            rig.close()
    assert len(asked) == 2
    assert "since=0" in asked[0]
    assert "since=5%7Ethor.m.1" in asked[1]


CHANGED = """(() => {
  window.__asked = [];
  const plain = window.fetch.bind(window);
  window.fetch = async (url, options) => {
    if (!String(url).includes('/api/vectors')) { return plain(url, options); }
    window.__asked.push(String(url));
    const model = window.__asked.length === 1 ? 'first-model' : 'second-model';
    const answer = {room: 'r', model, dimension: 256, count: 0, messages: 0,
      not_drawn: 0, ids: [], vectors: '', cursor: '5~thor.m.1', more: true};
    return new Response(JSON.stringify(answer), {status: 200});
  };
})()"""


def test_a_change_of_model_reads_the_drawing_afresh(pg_conn, pg_dsn) -> None:
    """Two models' vectors are two spaces: the second model's are never appended to the first's."""
    with web_on_node(pg_dsn, BEHIND_PROXY) as (node, web, _):
        alice = agent(node)
        room = alice.create_room("changed")
        alice.join(room)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in_forwarded(web, ANN)
        assert form(web, "/join", ANN, cookie, {"room": room}, forwarded=True).status == 303
        rig = BrowserRig(BINARY, web.socket, ANN)
        try:
            browser = rig.browser
            browser.call("Page.addScriptToEvaluateOnNewDocument", {"source": CHANGED})
            browser.open(rig.url(f"/drawing?room={room}"))
            browser.wait_for("window.__asked && window.__asked.length >= 4")
            browser.eval("new Promise((done) => setTimeout(() => done(true), 1000))")
            asked = browser.eval("window.__asked")
        finally:
            rig.close()
    since = [url.split("since=")[1] for url in asked]
    assert since == ["0", "5%7Ethor.m.1", "0", "5%7Ethor.m.1"]
