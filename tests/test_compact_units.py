"""The compact program's parts without a node: the load, the asks, the configuration, the request.

The gateway is a stand-in on 127.0.0.1 (``tests/embed_support.py``), never a real gateway.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from culture_chat.compact import asks
from culture_chat.compact.config import ConfigError, budgets, parse
from culture_chat.compact.gateway import MAX_TEXT, ChatGateway
from culture_chat.compact.load import Budget, Context, context_of
from culture_chat.compact.stretch import transcript
from culture_chat.embed.gateway import GatewayError
from tests.embed_support import stand_in

ROOM = "thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.2"
GATEWAY = "http://127.0.0.1:4000"


def _post(seq: int, text: str = "hello", thread: str | None = None, wall: int = 0) -> dict:
    data = {"text": text, **({"thread": thread} if thread else {})}
    event_id = f"thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.{seq}"
    hlc = {"wall_ms": wall or 1_000 + seq, "logical": 0}
    sender = {"kind": "agent", "id": "thor-alice"}
    return {"id": event_id, "type": "message.post", "room": ROOM, "hlc": hlc, "sender": sender,
            "data": data}  # fmt: skip


def _compaction(seq: int, first: str, last: str, text: str = "gist") -> dict:
    event = _post(seq)
    event.update(type="room.compaction", data={"first": first, "last": last, "model": "m",
                                               "text": text})  # fmt: skip
    return event


# -- the load ---------------------------------------------------------------------


def test_a_compaction_takes_its_stretch_out_of_the_load_and_keeps_its_text() -> None:
    posts = [_post(seq, "x" * 10) for seq in range(3, 9)]
    context = context_of(posts)
    assert context.load.messages == 6
    assert context.load.chars == 60
    context.add(_compaction(9, posts[0]["id"], posts[3]["id"], "y" * 5))
    assert context.load.messages == 2
    assert context.load.chars == 25
    assert context.covered == {"thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.9": 4}
    assert [e.id for e in context.tail] == [p["id"] for p in posts[4:]]


def test_a_compaction_whose_bounds_are_not_held_takes_nothing_until_they_are() -> None:
    context = context_of([_post(3), _post(4), _post(5, wall=9_000)])
    compaction = _compaction(6, _post(3)["id"], _post(7)["id"])  # its hlc is 1006: after 3, 4
    context.add(compaction)
    assert len(context.tail) == 3  # never "up to the compaction itself"
    assert not context.resolved(compaction["id"])
    context.add(_post(7))  # its last comes later (wall 1007): now the stretch is 3, 4 and 7
    assert [e.id for e in context.tail] == ["thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.5"]
    assert context.covered[compaction["id"]] == 3


def test_a_compaction_whose_bounds_are_out_of_order_takes_nothing() -> None:
    context = context_of([_post(3), _post(4)])
    context.add(_compaction(6, _post(4)["id"], _post(3)["id"]))
    assert len(context.tail) == 2


def test_thread_replies_and_thread_compactions_are_not_the_room_s_conversation() -> None:
    root = _post(3)
    reply = _post(4, thread=root["id"])
    thread_compaction = _compaction(5, reply["id"], reply["id"])
    thread_compaction["data"]["thread"] = root["id"]
    context = context_of([root, reply, thread_compaction])
    assert context.load.messages == 1
    assert context.load.compactions == 0


def test_the_stretch_leaves_the_newest_out_and_stops_at_the_request_s_bounds() -> None:
    context = context_of([_post(seq, "x" * 10) for seq in range(3, 13)])  # 10 messages
    assert len(context.stretch(keep=3, most=100, most_chars=10_000)) == 7
    assert len(context.stretch(keep=3, most=4, most_chars=10_000)) == 4
    assert len(context.stretch(keep=3, most=100, most_chars=25)) == 2
    assert len(context.stretch(keep=0, most=100, most_chars=1)) == 1  # always one
    assert context.stretch(keep=10, most=100, most_chars=10_000) == []


def test_only_the_messages_make_the_program_compact_by_itself() -> None:
    context = Context()
    context.add(_post(3, "x" * 10))
    context.add(_compaction(4, "thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.3",
                            "thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.3", "y" * 500))  # fmt: skip
    budget = Budget(messages=10, chars=100)
    assert context.load.over(budget)  # the context is over: the page says so
    assert not context.tail_over(budget)  # but its compaction's text never asks for another
    assert context.load.share(budget) == 1.0


def test_the_stretch_is_one_line_per_message_in_display_order() -> None:
    text = transcript([_post(4, "second"), _post(3, "first\nwith a second line")])
    lines = text.split("\n")
    assert len(lines) == 2
    assert lines[0].endswith("thor-alice: first\\nwith a second line")
    assert lines[1].endswith("thor-alice: second")


# -- the asks ---------------------------------------------------------------------


def test_an_ask_is_one_file_per_room_owner_only(tmp_path) -> None:
    where = tmp_path / "compact-asks"
    assert asks.ask(where, ROOM, "operator")
    assert not asks.ask(where, ROOM, "page ann@example.com")  # one waits already
    assert stat.S_IMODE(where.stat().st_mode) == 0o700
    (found,) = asks.pending(where)
    assert stat.S_IMODE(found.path.stat().st_mode) == 0o600
    assert (found.room, found.by) == (ROOM, "operator")
    asks.done(found.path)
    assert asks.pending(where) == []


@pytest.mark.parametrize("room", ["general", "../thor.01ARZ3NDEKTSV4RRFFQ69G5FAV.2", ""])
def test_an_ask_names_a_room_id(tmp_path, room) -> None:
    with pytest.raises(asks.AskError):
        asks.ask(tmp_path, room, "operator")


def test_the_asks_are_bounded_and_a_file_that_cannot_be_read_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(asks, "MOST", 2)
    asks.ask(tmp_path, ROOM, "operator")
    asks.ask(tmp_path, ROOM[:-1] + "3", "operator")
    with pytest.raises(asks.AskError, match="already wait"):
        asks.ask(tmp_path, ROOM[:-1] + "4", "operator")
    (tmp_path / f"{ROOM}.ask").write_text("not json")
    assert [a.room for a in asks.pending(tmp_path)] == [ROOM[:-1] + "3"]
    assert not (tmp_path / f"{ROOM}.ask").exists()


# -- the configuration ------------------------------------------------------------


def test_the_configuration_names_the_gateway_and_the_model() -> None:
    config = parse({"gateway": GATEWAY, "model": "chat-lane", "rooms": {ROOM: {"messages": 9}}})
    assert config.gateway == ("127.0.0.1", 4000)
    assert config.model == "chat-lane"
    assert config.budgets.of(ROOM) == Budget(9, 120_000)
    assert config.budgets.of(ROOM[:-1] + "3") == Budget()


@pytest.mark.parametrize(
    "data",
    [
        {"gateway": GATEWAY},  # no model: the design names none
        {"gateway": "http://localhost:4000", "model": "m"},
        {"gateway": "http://10.0.0.1:4000", "model": "m"},
        {"gateway": GATEWAY, "model": "m", "rooms": {"general": {}}},
        {"gateway": GATEWAY, "model": "m", "budget": {"messages": 0}},
        {"gateway": GATEWAY, "model": "m", "keep": -1},
        {"gateway": GATEWAY, "model": "m", "compactor": [ROOM]},
    ],
)
def test_a_configuration_that_cannot_be_used_is_refused(data) -> None:
    with pytest.raises(ConfigError):
        parse(data)


def test_the_page_reads_the_budgets_and_falls_back_to_the_defaults(tmp_path) -> None:
    path = tmp_path / "compact.json"
    assert budgets(path).of(ROOM) == Budget()
    path.write_text(json.dumps({"budget": {"messages": 3, "chars": 50}}))
    assert budgets(path).of(ROOM) == Budget(3, 50)
    path.write_text("{")
    assert budgets(path).of(ROOM) == Budget()


# -- the request ------------------------------------------------------------------


def _gateway(fake) -> ChatGateway:
    host, port = fake.server.server_address[:2]
    return ChatGateway((host, port), "k-" + os.urandom(8).hex())


def test_the_request_is_the_chat_shape_and_the_answer_its_text() -> None:
    with stand_in() as fake:
        fake.chat_text = "  the gist  " + "z" * (MAX_TEXT + 10)
        text = _gateway(fake).compress("chat-lane", "instructions", "[t] a: b")
        assert text.startswith("the gist")
        assert len(text) == MAX_TEXT
        body = fake.counts.bodies[0]
        assert body["model"] == "chat-lane"
        assert body["messages"][0] == {"role": "system", "content": "instructions"}
        assert body["messages"][1] == {"role": "user", "content": "[t] a: b"}
        assert body["stream"] is False


@pytest.mark.parametrize("status, permanent", [(400, True), (429, False), (503, False)])
def test_a_failed_request_says_whether_to_try_again(status, permanent) -> None:
    with stand_in() as fake:
        fake.chat_status = status
        gateway = _gateway(fake)
        with pytest.raises(GatewayError) as caught:
            gateway.compress("m", "i", "a quiet stretch")
        assert caught.value.permanent is permanent
        assert "quiet stretch" not in str(caught.value)  # no text of the request in the error


def test_an_answer_without_text_is_a_failure() -> None:
    with stand_in() as fake:
        fake.chat_text = "   "
        gateway = _gateway(fake)
        with pytest.raises(GatewayError, match="no text"):
            gateway.compress("m", "i", "s")


def test_the_chat_client_reaches_loopback_only() -> None:
    with pytest.raises(ValueError, match="loopback"):
        ChatGateway(("10.0.0.1", 4000), "k")


def test_a_late_message_stays_in_the_context_and_no_stretch_takes_it() -> None:
    posts = [_post(seq, wall=1_000 + 10 * seq) for seq in range(3, 8)]
    context = context_of(posts)
    compaction = _compaction(9, posts[0]["id"], posts[2]["id"])
    compaction["hlc"]["wall_ms"] = 5_000
    context.add(compaction)
    late = _post(20, wall=1_045)  # between posts 4 and 5: inside the stretch
    context.add(late)
    assert [e.id for e in context.tail] == [posts[3]["id"], posts[4]["id"], late["id"]]
    assert context.load.messages == 3  # an agent's context still holds it
    assert context.owner(context.tail[-1].order) == compaction["id"]
    assert late["id"] not in [e.id for e in context.stretch(0, 100, 10**6)]
    assert context.owned(compaction["id"]) == 4
