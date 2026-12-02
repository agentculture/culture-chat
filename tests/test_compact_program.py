"""The compact program end to end: a real node, the compactor account, a stand-in gateway.

Acceptance (t15): after a compaction the log has exactly one more row and a replay from position
0 returns every original message (spec c24, h22); while the stand-in gateway says hold, or its
status cannot be read, it counts 0 chat requests (h40 of D3's frame, h35: the count is the
stand-in's own). It compacts by itself when a room passes its budget, on the operator's ask
otherwise, one request at a time, and puts no message text in a log line.
"""

from __future__ import annotations

from culture_chat.compact import asks
from culture_chat.compact.load import Budget, context_of
from tests.compact_support import MODEL, compact_run, log_rows, post_many


def test_a_compaction_adds_exactly_one_row_and_a_replay_returns_every_original() -> None:
    with compact_run() as run:
        ids = post_many(run, 8)
        compactor = run.compactor(keep=2)
        run.fake.admit = False
        assert compactor.step() == "hold"  # it joined and read the room; nothing was sent
        before = log_rows(run.node)
        run.fake.admit = True
        assert compactor.step() == "done"
        assert log_rows(run.node) == before + 1
        assert run.fake.counts.chats == 1
        history = run.alice.history(run.room)
        posts = [e["id"] for e in history if e["type"] == "message.post"]
        assert posts == ids  # every original, still there, in order
        (compaction,) = run.compactions()
        assert compaction["sender"] == {"kind": "agent", "id": "thor-compact"}
        data = compaction["data"]
        assert data["first"] == ids[0]
        assert data["last"] == ids[5]  # the newest two are kept out of the stretch
        assert data["model"] == MODEL
        assert data["text"] == run.fake.chat_text
        assert "thread" not in data


def test_the_load_falls_after_a_compaction_and_no_message_is_lost() -> None:
    with compact_run() as run:
        post_many(run, 8)
        loaded = context_of(run.alice.history(run.room)).load
        assert loaded.messages == 8
        run.compactor(keep=2).step()
        after = context_of(run.alice.history(run.room)).load
        assert after.messages == 2
        assert after.chars < loaded.chars
        assert after.compactions == 1
        posts = [e for e in run.alice.history(run.room) if e["type"] == "message.post"]
        assert len(posts) == 8


def test_while_the_gateway_says_hold_no_request_is_sent() -> None:
    with compact_run() as run:
        post_many(run, 8)
        assert asks.ask(run.asks_dir, run.room, "operator")
        run.fake.admit = False
        compactor = run.compactor()
        for _ in range(3):
            assert compactor.step() == "hold"
        assert run.fake.counts.chats == 0
        assert run.fake.counts.status >= 1  # it asked, and was told hold
        assert run.compactions() == []
        assert asks.waiting(run.asks_dir, run.room)  # the ask waits for the hold to end
        assert sum("not sending" in line for line in run.lines) == 1  # said once


def test_a_status_that_cannot_be_read_sends_nothing() -> None:
    with compact_run() as run:
        post_many(run, 8)
        run.fake.status_body = b"not json"
        assert run.compactor().step() == "hold"
        run.fake.status_body = None
        run.fake.admit = None  # a gateway without the signal
        assert run.compactor().step() == "hold"
        assert run.fake.counts.chats == 0


def test_under_its_budget_a_room_is_compacted_only_when_the_operator_asks() -> None:
    with compact_run() as run:
        ids = post_many(run, 4)
        compactor = run.compactor(budget=Budget(100, 100_000), keep=1)
        compactor.step()
        assert run.fake.counts.chats == 0
        assert asks.ask(run.asks_dir, run.room, "operator")
        assert not asks.ask(run.asks_dir, run.room, "operator")  # one ask per room
        compactor.step()
        assert run.fake.counts.chats == 1
        assert [c["data"]["last"] for c in run.compactions()] == [ids[2]]
        assert not asks.waiting(run.asks_dir, run.room)  # taken up
        assert any("asked by operator" in line for line in run.lines)


def test_an_ask_for_a_room_the_mark_does_not_name_is_dropped_and_sends_nothing() -> None:
    with compact_run() as run:
        post_many(run, 8, room=run.other)
        assert asks.ask(run.asks_dir, run.other, "operator")
        run.compactor(budget=Budget(100, 100_000)).step()
        assert run.fake.counts.chats == 0
        assert not asks.waiting(run.asks_dir, run.other)
        assert run.compactions(run.other) == []
        assert any(f"room {run.other} dropped" in line for line in run.lines)


def test_an_ask_with_nothing_to_compact_is_dropped() -> None:
    with compact_run() as run:
        post_many(run, 2)
        assert asks.ask(run.asks_dir, run.room, "operator")
        run.compactor(budget=Budget(100, 100_000), keep=2).step()
        assert run.fake.counts.chats == 0
        assert not asks.waiting(run.asks_dir, run.room)
        assert any("nothing to compact" in line for line in run.lines)


def test_one_request_at_a_time_and_the_request_carries_the_stretch() -> None:
    with compact_run() as run:
        second = run.alice.create_room("second")
        run.alice.join(second)
        from tests.server_support import compact_rooms

        compact_rooms(run.node, "thor-compact", [run.room, second])
        post_many(run, 8)
        post_many(run, 8, room=second)
        run.fake.delay = 0.2
        compactor = run.compactor(keep=2)
        compactor.step()
        assert run.fake.counts.chats == 2, run.lines  # both rooms were over their budget
        assert run.fake.counts.most_in_flight == 1
        body = run.fake.counts.bodies[0]
        assert body["model"] == MODEL
        assert [m["role"] for m in body["messages"]] == ["system", "user"]
        assert "message number 0" in body["messages"][1]["content"]
        assert "message number 7" not in body["messages"][1]["content"]  # kept out
        assert run.fake.counts.auth[0].startswith("Bearer k-")


def test_a_refused_request_is_not_tried_again_until_the_room_changes() -> None:
    with compact_run() as run:
        post_many(run, 8)
        run.fake.chat_status = 400
        compactor = run.compactor()
        compactor.step()
        compactor.step()
        assert run.fake.counts.chats == 1
        assert run.compactions() == []
        run.alice.post(run.room, "one more")
        compactor.step()
        assert run.fake.counts.chats == 2


def test_no_message_text_and_no_compressed_text_reaches_a_log_line() -> None:
    with compact_run() as run:
        post_many(run, 8)
        run.fake.chat_text = "a compressed secret gist"
        run.compactor().step()
        assert run.compactions()
        assert all("message number" not in line for line in run.lines)
        assert all("secret gist" not in line for line in run.lines)
