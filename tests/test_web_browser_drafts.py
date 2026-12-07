"""What a refresh of an open page keeps and replaces, in a real headless browser.

A page fetches itself again when the person comes back to its tab, when the stream reconnects
and when a post is refused. An answer typed into a run's question and not sent must survive
that; the Runs page must follow a grant that changed; a thread that closes takes its question's
answer form away; a page whose room is no longer the person's is loaded again. Skipped without
a browser binary (then NOT VERIFIED), like ``tests/test_web_browser.py``.
"""

from __future__ import annotations

import pytest

from culture_chat.client import Client
from tests.browser_support import BrowserError, browser_binary
from tests.person_support import ANN, BEN, open_person, revoke
from tests.test_web_browser import STREAM_OPEN, _open_room
from tests.test_web_browser_grants import (
    BACK_TO_THE_TAB,
    BRIDGE,
    REFRESHED,
    RUN_ID,
    _come_back,
    _level,
    reading,
)

pytestmark = pytest.mark.skipif(
    browser_binary() is None,
    reason="no Chrome or Chromium on PATH: the browser checks are NOT VERIFIED",
)
ANSWER = "document.querySelector('form.answer textarea')"
FORMS = "document.querySelectorAll('form.answer').length"
DRAFT = "blue, I think; let me check"


def _ask(node, room: str) -> tuple[Client, str]:
    bridge = Client.connect(BRIDGE, node.secrets[BRIDGE], socket_path=node.socket)
    bridge.join(room)
    question = bridge.send(
        "message.post",
        {"text": "which colour?", "run": {"run_id": RUN_ID, "kind": "question"}},
        room=room,
    )
    return bridge, question


def _open(rig, path: str) -> None:
    rig.browser.open(rig.url(path))
    rig.browser.wait_for(STREAM_OPEN)
    rig.browser.wait_for("document.body.dataset.refreshed")


def _after_a_load(browser, condition: str) -> None:
    """Wait for ``condition`` across a load the page starts by itself: a wait that the load
    interrupts is begun again on the new document."""
    for _ in range(5):
        try:
            browser.wait_for(condition)
            return
        except BrowserError as err:
            if "navigated" not in str(err):
                raise
    raise AssertionError(f"never true after the page loaded again: {condition}")


def test_an_answer_typed_and_not_sent_is_kept_when_the_person_comes_back_to_the_tab(
    pg_conn, pg_dsn
) -> None:
    with reading(pg_conn, pg_dsn, "write") as (node, _alice, room, rig):
        browser = rig.browser
        _, question = _ask(node, room)
        for path in (f"/room?id={room}", f"/thread?room={room}&root={question}"):
            _open(rig, path)
            browser.eval(
                f"(() => {{ const box = {ANSWER}; box.focus(); box.value = {DRAFT!r}; }})()"
            )
            _come_back(browser)
            assert browser.eval(f"{ANSWER}.value") == DRAFT, path
            assert browser.eval(f"document.activeElement === {ANSWER}") is True, path
            assert browser.eval("document.getElementById('unsent')") is None, path
        assert browser.problems() == []


def test_the_runs_page_follows_a_grant_that_changes(pg_conn, pg_dsn) -> None:
    with reading(pg_conn, pg_dsn, "write") as (node, _alice, room, rig):
        browser = rig.browser
        _ask(node, room)
        _open(rig, f"/runs?room={room}")
        assert browser.eval(FORMS) == 1
        browser.eval(f"{ANSWER}.value = {DRAFT!r}")
        _level(pg_conn, node, room, "read")
        _come_back(browser)
        assert browser.eval(FORMS) == 0
        assert browser.eval("document.body.dataset.post") == "read"
        # the answer that can no longer be sent is still on the page, to be copied
        assert browser.eval("document.querySelector('#unsent textarea').value") == DRAFT
        _level(pg_conn, node, room, "write")
        _come_back(browser)
        assert browser.eval(FORMS) == 1


def test_a_run_that_asks_appears_on_the_open_runs_page(pg_conn, pg_dsn) -> None:
    with reading(pg_conn, pg_dsn, "write") as (node, _alice, room, rig):
        _open(rig, f"/runs?room={room}")
        assert rig.browser.eval(FORMS) == 0
        _ask(node, room)
        rig.browser.wait_for(f"{FORMS} === 1")


def test_a_thread_that_closes_takes_the_answer_form_away(pg_conn, pg_dsn) -> None:
    with reading(pg_conn, pg_dsn, "write") as (node, alice, room, rig):
        browser = rig.browser
        _, question = _ask(node, room)
        _open(rig, f"/thread?room={room}&root={question}")
        assert browser.eval(FORMS) == 1
        alice.close_thread(room, question)
        browser.wait_for("document.getElementById('post').dataset.post === 'closed'")
        assert browser.eval(FORMS) == 0
        assert browser.eval("document.getElementById('composer-text')") is None


def test_a_refresh_asked_for_during_another_is_followed_by_one_more(pg_conn, pg_dsn) -> None:
    with reading(pg_conn, pg_dsn, "write") as (_node, _alice, room, rig):
        browser = rig.browser
        _open_room(rig, room)
        before = browser.eval(REFRESHED)
        browser.eval(f"{BACK_TO_THE_TAB}; {BACK_TO_THE_TAB}")
        browser.wait_for(f"{REFRESHED} === {before} + 2")


def test_a_page_whose_room_is_no_longer_the_person_s_is_loaded_again(pg_conn, pg_dsn) -> None:
    with reading(pg_conn, pg_dsn, "write") as (node, _alice, room, rig):
        browser = rig.browser
        _open_room(rig, room)
        revoke(pg_conn, ANN, room)
        with open_person(node, BEN):
            pass
        browser.eval(BACK_TO_THE_TAB)
        _after_a_load(browser, "document.body.dataset.view === 'refusal'")
        assert "There is no such room or thread here" in browser.eval("document.body.innerText")
