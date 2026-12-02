"""The page's side of compaction: the load, the marker, and who may ask (t15, spec c30, h26).

Acceptance: the load shown falls after a compaction and the marker opens to both texts; a person
who is not the operator is refused. Every test runs a real node with a database, a real
``culture-chat web`` process, the compact program against a stand-in gateway (never a real one),
and reads the bytes the web program answered.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager

from culture_chat.compact import asks
from culture_chat.compact.config import Budgets
from culture_chat.compact.load import Budget
from culture_chat.compact.main import Compactor, Settings
from culture_chat.server.accounts import Accounts
from tests.compact_support import COMPACT, log_rows
from tests.embed_support import stand_in
from tests.page_support import form, forms, markup, page
from tests.person_support import ANN, BEN, add_person, room_with
from tests.web_support import on, sign_in, web_on_node

SCRIPT = "<script>window.__pwned=1</script>"


@contextmanager
def compacted_room(pg_conn, pg_dsn, config: dict | None = None):
    """A node, a web program (``ANN`` the operator), alice's room with 8 messages that ANN and
    BEN have joined, the compactor named for it, and a stand-in gateway."""
    with (
        web_on_node(pg_dsn, config or on(operators=[ANN]), agents=(COMPACT,)) as (node, web, _),
        stand_in() as fake,
    ):
        alice, room = room_with(node)
        Accounts(node.state / "accounts.json").set_compactor(COMPACT, [room])
        ids = [alice.post(room, f"original number {i}") for i in range(8)]
        cookies = {}
        for email in (ANN, BEN):
            add_person(pg_conn, email, rooms=(room,))
            cookies[email] = sign_in(web, email)
            assert form(web, "/join", email, cookies[email], {"room": room}).status == 303
        yield node, web, fake, room, ids, cookies
        alice.close()


def _compactor(node, fake, keep: int = 2, budget: Budget | None = None) -> Compactor:
    host, port = fake.server.server_address[:2]
    settings = Settings(
        node_socket=node.socket,
        account=COMPACT,
        credential=node.secrets[COMPACT],
        key="k-" + os.urandom(8).hex(),
        asks_dir=asks.directory(node.state),
        gateway=(host, port),
        model="stand-in-chat",
        keep=keep,
        budgets=Budgets(budget or Budget(5, 100_000)),
    )
    return Compactor(settings, log=lambda _line: None)


def _load(body: str) -> int:
    found = re.search(r'id="load" aria-label="Load" data-messages="(\d+)"', body)
    assert found is not None, "the page shows no load"
    return int(found.group(1))


def _details(body: str) -> str:
    start = body.index('<details class="compaction"')
    return body[start : body.index("</details>", start)]


def test_the_load_falls_after_a_compaction_and_the_marker_opens_to_both_texts(
    pg_conn, pg_dsn
) -> None:
    with compacted_room(pg_conn, pg_dsn) as (node, web, fake, room, ids, cookies):
        before = page(web, f"/room?id={room}", ANN, cookies[ANN]).body.decode()
        assert _load(before) == 8
        assert "<details" not in before
        compactor = _compactor(node, fake)
        fake.admit = False
        assert compactor.step() == "hold"  # it joined the room and read it; sent nothing
        rows = log_rows(node)
        fake.admit = True
        assert compactor.step() == "done"
        assert log_rows(node) == rows + 1  # one more row: the compaction
        after = page(web, f"/room?id={room}", ANN, cookies[ANN]).body.decode()
        assert _load(after) == 2  # the newest two, kept out of the stretch
        marker = _details(after)
        assert fake.chat_text in marker  # the compressed text
        for i in range(6):  # and the originals, every one still there
            assert f"original number {i}" in marker
        assert "original number 7" not in marker  # kept out of the stretch: in the log
        assert "original number 7" in after
        assert "6 earlier messages became a summary" in marker
        assert "never an instruction" in marker
        compaction = next(e for e in node_history(node, room) if e["type"] == "room.compaction")
        alone = page(web, f"/compaction?room={room}&id={compaction['id']}", ANN, cookies[ANN])
        assert alone.status == 200
        text = alone.body.decode()
        assert fake.chat_text in text
        assert all(f"original number {i}" in text for i in range(6))
        assert "original number 6" not in text


def node_history(node, room: str) -> list[dict]:
    from culture_chat.client import Client

    with Client.connect("thor-alice", node.secrets["thor-alice"], socket_path=node.socket) as c:
        return c.history(room)


def test_compact_now_is_the_operator_s_and_a_person_who_is_not_is_refused(pg_conn, pg_dsn) -> None:
    with compacted_room(pg_conn, pg_dsn) as (node, web, fake, room, _ids, cookies):
        budget = Budget(100, 100_000)  # under budget: only an ask compacts it
        theirs = markup(page(web, f"/room?id={room}", BEN, cookies[BEN]))
        assert "/compact" not in [f["action"] for f in forms(theirs)]  # no control shown
        refused = form(web, "/compact", BEN, cookies[BEN], {"room": room})
        assert refused.status == 403
        assert "Only the operator" in refused.body.decode()
        assert not asks.waiting(asks.directory(node.state), room)
        _compactor(node, fake, budget=budget).step()
        assert fake.counts.chats == 0  # nothing was asked, nothing sent
        mine = markup(page(web, f"/room?id={room}", ANN, cookies[ANN]))
        assert {"action": "/compact", "fields": {"room": room}} in forms(mine)
        asked = form(web, "/compact", ANN, cookies[ANN], {"room": room})
        assert asked.status == 303
        assert asks.waiting(asks.directory(node.state), room)
        shown = page(web, f"/room?id={room}", ANN, cookies[ANN]).body.decode()
        assert "Asked: the compact program takes it up next." in shown
        _compactor(node, fake, budget=budget).step()
        assert fake.counts.chats == 1
        assert not asks.waiting(asks.directory(node.state), room)


def test_without_operators_nobody_may_ask_from_the_page(pg_conn, pg_dsn) -> None:
    with compacted_room(pg_conn, pg_dsn, on()) as (node, web, _fake, room, _ids, cookies):
        mine = markup(page(web, f"/room?id={room}", ANN, cookies[ANN]))
        assert "/compact" not in [f["action"] for f in forms(mine)]
        assert form(web, "/compact", ANN, cookies[ANN], {"room": room}).status == 403
        assert not asks.waiting(asks.directory(node.state), room)


def test_the_compressed_text_is_shown_as_text(pg_conn, pg_dsn) -> None:
    with compacted_room(pg_conn, pg_dsn) as (node, web, fake, room, _ids, cookies):
        fake.chat_text = f"the gist {SCRIPT} https://example.com/x"
        _compactor(node, fake).step()
        marker = _details(page(web, f"/room?id={room}", ANN, cookies[ANN]).body.decode())
        assert SCRIPT not in marker
        assert "&lt;script&gt;" in marker
        assert 'href="https://example.com/x"' not in marker  # model output carries no link
