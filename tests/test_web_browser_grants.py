"""A grant that changes while a page is open, in a real headless browser.

The page gets no event for a change of grant. It fetches itself again when the person comes back
to the tab and when a post is refused, and then replaces the composer's place only when its
state changed: a draft in a composer that stays is kept. A run's question that arrives on a
reader's page has no answer form. Skipped without a browser binary (then NOT VERIFIED), like
``tests/test_web_browser.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from culture_chat.client import Client
from culture_chat.server.accounts import Accounts
from tests.browser_support import BrowserRig, browser_binary
from tests.page_support import form
from tests.person_support import ANN, BEN, add_person, agent, grant, open_person, set_level
from tests.test_web_browser import _open_room
from tests.web_support import BEHIND_PROXY, sign_in_forwarded, web_on_node

BINARY = browser_binary()
pytestmark = pytest.mark.skipif(
    BINARY is None, reason="no Chrome or Chromium on PATH: the browser checks are NOT VERIFIED"
)
BRIDGE = "thor-bridge"
RUN_ID = "thor-alice.run.01M8KQ4TABCDEFGHJKMNPQRSTV"
STATE = "document.getElementById('post').dataset.post"
REFRESHED = "Number(document.body.dataset.refreshed || '0')"
BACK_TO_THE_TAB = "document.dispatchEvent(new Event('visibilitychange'))"
DRAFT = "a draft the page must keep"


@contextmanager
def reading(pg_conn, pg_dsn, level: str) -> Iterator[tuple]:
    """A node with a bridge identity, alice's room, ann granted at ``level`` and joined."""
    with web_on_node(pg_dsn, BEHIND_PROXY, agents=(BRIDGE,)) as (node, web, _):
        Accounts(node.state / "accounts.json").set_bridge(BRIDGE, True)
        alice = agent(node)
        room = alice.create_room("grants")
        alice.join(room)
        add_person(pg_conn, ANN)
        add_person(pg_conn, BEN)
        grant(pg_conn, ANN, room, level)
        cookie = sign_in_forwarded(web, ANN)
        assert form(web, "/join", ANN, cookie, {"room": room}, forwarded=True).status == 303
        rig = BrowserRig(BINARY, web.socket, ANN)
        try:
            yield node, alice, room, rig
        finally:
            rig.close()


def _level(pg_conn, node, room: str, level: str) -> None:
    """Change ann's grant, and return once the node's copy holds a read begun after it."""
    set_level(pg_conn, ANN, room, level)
    with open_person(node, BEN):
        pass


def _come_back(browser) -> None:
    """The person comes back to the tab: the page fetches itself again, once."""
    before = browser.eval(REFRESHED)
    browser.eval(BACK_TO_THE_TAB)
    browser.wait_for(f"{REFRESHED} > {before}")


def test_a_grant_made_writable_gives_the_open_page_a_composer_that_keeps_its_draft(
    pg_conn, pg_dsn
) -> None:
    with reading(pg_conn, pg_dsn, "read") as (node, _alice, room, rig):
        browser = rig.browser
        _open_room(rig, room)
        assert browser.eval(STATE) == "read"
        assert browser.eval("document.body.dataset.post") == "read"
        assert browser.eval("document.getElementById('composer-text')") is None
        _level(pg_conn, node, room, "write")
        _come_back(browser)
        assert browser.eval(STATE) == "write"
        assert browser.eval("document.body.dataset.post === undefined") is True
        browser.eval(f"document.getElementById('composer-text').value = {DRAFT!r}")
        _come_back(browser)  # nothing changed: the composer is the same element, with its draft
        assert browser.eval("document.getElementById('composer-text').value") == DRAFT
        assert browser.problems() == []


def test_a_grant_made_read_only_takes_the_composer_away_at_the_refused_post(
    pg_conn, pg_dsn
) -> None:
    with reading(pg_conn, pg_dsn, "write") as (node, alice, room, rig):
        browser = rig.browser
        _open_room(rig, room)
        assert browser.eval(STATE) == "write"
        _level(pg_conn, node, room, "read")
        browser.eval(
            "(() => { const box = document.getElementById('composer-text');"
            " box.value = 'no longer allowed'; box.form.requestSubmit(); })()"
        )
        browser.wait_for(f"{STATE} === 'read'")  # no reload and no return to the tab
        assert browser.eval("document.getElementById('composer-text')") is None
        assert "This is not allowed here." in browser.eval(
            "document.getElementById('status').textContent"
        )
        assert "You may read this room, not post in it." in browser.eval("document.body.innerText")
        assert all(e["data"].get("text") != "no longer allowed" for e in alice.history(room))
        # the refused text is not thrown away with the box: it is shown, to be copied
        assert browser.eval("document.querySelector('#unsent textarea').value") == (
            "no longer allowed"
        )
        assert browser.eval("document.querySelector('#unsent textarea').readOnly") is True


def test_a_question_that_arrives_on_a_readers_page_has_no_answer_form(pg_conn, pg_dsn) -> None:
    with reading(pg_conn, pg_dsn, "read") as (node, _alice, room, rig):
        browser = rig.browser
        bridge = Client.connect(BRIDGE, node.secrets[BRIDGE], socket_path=node.socket)
        bridge.join(room)
        _open_room(rig, room)
        bridge.send(
            "message.post",
            {"text": "keep or drop?", "run": {"run_id": RUN_ID, "kind": "question"}},
            room=room,
        )
        browser.wait_for("document.querySelector('section.run[data-kind=question]')")
        assert browser.eval("document.querySelectorAll('form.answer').length") == 0
        assert browser.eval("document.querySelectorAll('form.js-post').length") == 0
