"""A run in the pages: a card, whose answer is a reply in the run's thread.

A message that carries ``run`` (posted by a bridge identity) and a ``run.notice`` are run
output. The page shows them as a card and offers one control, a reply in the run's thread; the
page never talks to the run bridge or the control API (design record Decision 6).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from culture_chat.client import Client
from culture_chat.web.history import Stretch
from culture_chat.web.pages.compaction import compaction_main
from tests.db_roles_support import WEB_ROLE, login_as
from tests.page_support import form, forms, markup, page
from tests.person_support import ANN, WEB, add_person, grant
from tests.server_support import Node, running_node
from tests.web_support import running_web, sign_in, web_env

BRIDGE = "thor-bridge"
RUN_ID = "thor-alice.run.01M8KQ4TABCDEFGHJKMNPQRSTV"
QUESTION = "What should happen to the 214 threads with no room? <b>keep</b> or drop"


@contextmanager
def run_rig(dsn: str) -> Iterator[tuple[Node, object, Client, Client, str]]:
    """A node with a bridge identity, a web program, an agent's room the bridge posts in."""
    with running_node(
        agents=("thor-alice", BRIDGE, WEB),
        bridges=(BRIDGE,),
        webs=(WEB,),
        env={"CULTURE_CHAT_PG_DSN": dsn},
    ) as node:
        alice = Client.connect("thor-alice", node.secrets["thor-alice"], socket_path=node.socket)
        bridge = Client.connect(BRIDGE, node.secrets[BRIDGE], socket_path=node.socket)
        room = alice.create_room("d3-chat-split")
        alice.join(room)
        bridge.join(room)
        with (
            login_as(dsn, dsn, WEB_ROLE) as web_dsn,
            running_web(node.socket, web_env(node, web_dsn)) as web,
        ):
            yield node, web, alice, bridge, room


def _question(bridge: Client, room: str) -> str:
    return bridge.send(
        "message.post",
        {"text": QUESTION, "run": {"run_id": RUN_ID, "kind": "question"}},
        room=room,
    )


def test_a_run_question_is_a_card_whose_answer_is_a_reply_in_its_thread(pg_conn, pg_dsn) -> None:
    with run_rig(pg_dsn) as (_node, web, alice, bridge, room):
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        question = _question(bridge, room)
        resp = page(web, f"/room?id={room}", ANN, cookie)
        parsed = markup(resp)
        cards = [a for a in parsed.all("section") if a.get("aria-label") == "Run"]
        assert len(cards) == 1
        assert cards[0]["data-run"] == RUN_ID
        text = parsed.joined()
        assert QUESTION in text
        assert RUN_ID in text
        assert b"<b>keep</b>" not in resp.body
        # the one control: a reply in the run's thread, answering the question
        answer = [f for f in forms(parsed) if f["fields"].get("reply_to") == question]
        assert len(answer) == 1
        assert answer[0]["action"] == "/post"
        assert answer[0]["fields"] == {"room": room, "thread": question, "reply_to": question}
        # nothing in the page reaches the bridge or the control API
        assert b"/v1/runs" not in resp.body
        assert b"steer" not in resp.body.lower()
        alice.subscribe(rooms=[room])
        sent = form(web, "/post", ANN, cookie, {**answer[0]["fields"], "text": "keep"})
        assert sent.status == 303
        reply = alice.wait_for(lambda f: f["event"]["data"].get("text") == "keep")
        assert reply["event"]["sender"] == {"kind": "person", "email": ANN}
        assert reply["event"]["data"]["thread"] == question
        assert reply["event"]["data"]["reply_to"] == question
        assert "run" not in reply["event"]["data"]


def test_a_run_notice_and_a_result_are_shown_as_run_output_in_the_thread(pg_conn, pg_dsn) -> None:
    with run_rig(pg_dsn) as (_node, web, _alice, bridge, room):
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        question = _question(bridge, room)
        bridge.send(
            "run.notice",
            {
                "text": "a reply from <i>someone else</i> is not passed on",
                "thread": question,
                "reply_to": question,
                "run_id": RUN_ID,
            },
            room=room,
        )
        bridge.send(
            "message.post",
            {
                "text": "succeeded: moved 38 rooms",
                "thread": question,
                "run": {"run_id": RUN_ID, "kind": "result"},
            },
            room=room,
        )
        resp = page(web, f"/thread?room={room}&root={question}", ANN, cookie)
        parsed = markup(resp)
        notices = [a for a in parsed.all("section") if a.get("aria-label") == "Run notice"]
        assert len(notices) == 1
        assert "a reply from <i>someone else</i> is not passed on" in parsed.joined()
        cards = [a for a in parsed.all("section") if a.get("aria-label") == "Run"]
        assert [c["data-kind"] for c in cards] == ["question", "result"]
        # a result asks nothing: only the question offers an answer
        answers = [f for f in forms(parsed) if "reply_to" in f["fields"]]
        assert [f["fields"]["reply_to"] for f in answers] == [question]
        # the list of runs shows the run once, by its latest post
        runs = markup(page(web, f"/runs?room={room}", ANN, cookie))
        run_cards = [a for a in runs.all("section") if a.get("aria-label") == "Run"]
        assert [c["data-run"] for c in run_cards] == [RUN_ID]
        assert "succeeded: moved 38 rooms" in runs.joined()


def test_a_reader_sees_a_run_question_with_no_answer_form(pg_conn, pg_dsn) -> None:
    with run_rig(pg_dsn) as (_node, web, _alice, bridge, room):
        add_person(pg_conn, ANN)
        grant(pg_conn, ANN, room, "read")
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        question = _question(bridge, room)
        targets = (
            f"/room?id={room}",
            f"/thread?room={room}&root={question}",
            f"/runs?room={room}",
        )
        for target in targets:
            parsed = markup(page(web, target, ANN, cookie))
            cards = [a for a in parsed.all("section") if a.get("aria-label") == "Run"]
            assert len(cards) == 1, target
            assert QUESTION in parsed.joined()
            assert [f for f in forms(parsed) if f["action"] == "/post"] == [], target


def test_a_question_in_a_closed_thread_has_no_answer_form(pg_conn, pg_dsn) -> None:
    with run_rig(pg_dsn) as (_node, web, alice, bridge, room):
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        question = _question(bridge, room)
        alice.close_thread(room, question)
        targets = (
            f"/room?id={room}",
            f"/thread?room={room}&root={question}",
            f"/runs?room={room}",
        )
        for target in targets:
            parsed = markup(page(web, target, ANN, cookie))
            assert QUESTION in parsed.joined()
            answers = [f for f in forms(parsed) if f["fields"].get("reply_to") == question]
            assert answers == [], target


def test_a_reader_sees_no_answer_form_among_a_compaction_s_originals() -> None:
    room = {"id": "thor.01M8KQ4TABCDEFGHJKMNPQRSTV.1", "name": "general"}
    question = {
        "id": "thor.01M8KQ4TABCDEFGHJKMNPQRSTV.4",
        "type": "message.post",
        "room": room["id"],
        "sender": {"kind": "agent", "id": BRIDGE},
        "hlc": {"wall_ms": 1764504000000},
        "data": {"text": QUESTION, "run": {"run_id": RUN_ID, "kind": "question"}},
    }
    compaction = {
        "id": "thor.01M8KQ4TABCDEFGHJKMNPQRSTV.9",
        "type": "room.compaction",
        "room": room["id"],
        "hlc": {"wall_ms": 1764504000900},
        "data": {"text": "a summary", "model": "a-model"},
    }
    stretch = Stretch(compaction=compaction, resolved=True, count=1, originals=[question])
    assert 'class="answer' in compaction_main(room, ANN, stretch)
    assert 'class="answer' not in compaction_main({**room, "writable": False}, ANN, stretch)
