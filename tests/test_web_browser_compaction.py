"""The load and a compaction's marker in a real headless browser, at 390 pixels (t15).

The operator presses "Compact now", the compact program (against a stand-in gateway) compacts,
the page's stream brings the compaction and the page fetches itself again: the load falls, the
marker stands where the stretch was, and opening it shows the compressed text and a link to the
originals (on the compaction's own page),
with no overflow and no target under 44 pixels. Skipped without a browser binary (then NOT
VERIFIED), like ``tests/test_web_browser.py``.
"""

from __future__ import annotations

import pytest

from culture_chat.server.accounts import Accounts
from tests.browser_support import BrowserRig, browser_binary
from tests.compact_support import COMPACT
from tests.embed_support import stand_in
from tests.page_support import form
from tests.person_support import ANN, add_person, agent
from tests.test_web_browser import LAYOUT, _open_room
from tests.test_web_compaction import _compactor
from tests.web_support import on, sign_in_forwarded, web_on_node

BINARY = browser_binary()
pytestmark = pytest.mark.skipif(
    BINARY is None, reason="no Chrome or Chromium on PATH: the browser checks are NOT VERIFIED"
)
LOADED = "Page.loadEventFired"
LOAD = "Number(document.getElementById('load').dataset.messages)"


def test_compact_now_then_the_marker_opens_to_both_texts_at_390_pixels(pg_conn, pg_dsn) -> None:
    with (
        web_on_node(pg_dsn, on(operators=[ANN], forwarded_host=True), agents=(COMPACT,)) as (
            node,
            web,
            _,
        ),
        stand_in() as fake,
    ):
        alice = agent(node)
        room = alice.create_room("compacted")
        alice.join(room)
        Accounts(node.state / "accounts.json").set_compactor(COMPACT, [room])
        for i in range(12):
            alice.post(room, f"original {i}: a line of ordinary length for the phone")
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in_forwarded(web, ANN)
        assert form(web, "/join", ANN, cookie, {"room": room}, forwarded=True).status == 303
        fake.chat_text = "The gist: they agreed on the plan, and the run goes first."
        rig = BrowserRig(BINARY, web.socket, ANN)
        try:
            browser = rig.browser
            browser.phone(390, 844)
            _open_room(rig, room)
            assert browser.eval(LOAD) == 12
            before = browser.eval(LAYOUT)
            assert before["scroll"] <= 390, before
            assert before["small"] == [], before["small"]
            browser.events = [e for e in browser.events if e.get("method") != LOADED]
            browser.eval("document.querySelector('form.compact-now button').click()")
            browser.wait_event(LOADED)  # the plain form posts, and the room's page comes back
            browser.wait_for("document.body.innerText.includes('Asked: the compact program')")
            compactor = _compactor(node, fake, keep=2)
            fake.admit = False
            assert compactor.step() == "hold"  # it joins the room now, before the page opens
            _open_room(rig, room)
            fake.admit = True
            assert compactor.step() == "done"  # the only event the page receives: its compaction
            browser.wait_for(f"{LOAD} === 2")  # the stream brought it; the page fetched itself
            browser.wait_for("document.querySelector('details.compaction')")
            browser.eval("document.querySelector('details.compaction summary').click()")
            opened = browser.wait_for(
                "document.querySelector('details.compaction').open"
                " && document.querySelector('details.compaction').innerText"
            )
            assert fake.chat_text in opened  # the compressed text
            assert "The original messages of this stretch" in opened  # a link to them
            assert "original 0:" not in opened  # the originals are on the compaction's page
            shown = browser.eval("document.body.innerText")
            assert "original 9:" not in shown  # the stretch's messages left the room's log
            assert "original 10:" in shown  # the newest two stayed in the log
            found = browser.eval(LAYOUT)
            assert found["scroll"] <= 390, found
            assert found["bodyScroll"] <= 390, found
            assert found["small"] == [], found["small"]
            assert browser.problems() == []
        finally:
            rig.close()
            alice.close()
