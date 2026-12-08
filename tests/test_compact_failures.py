"""The compact program when a request fails: the backoff, the bound, the refusals, the crash.

Review items 3, 5 and 6: a failure that may pass is counted against the stretch, with a backoff
kept across passes and a bound after which the room is set aside; the other rooms go on; a
permanent refusal is keyed to the stretch; an unexpected exception is counted the same way and
logged by its type; a crash is written as one; "nothing to compact" is said once. Every count
of requests is the stand-in's own (``tests/embed_support.py``) or this file's wrapper's.
"""

from __future__ import annotations

import pytest

from culture_chat.compact import attempts
from culture_chat.compact.load import Budget
from culture_chat.compact.main import Settings, run
from culture_chat.embed.gateway import GatewayError, status_error
from culture_chat.observe.files import COMPACT_FILE, read
from tests.compact_support import compact_run, post_many
from tests.server_support import compact_rooms


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Failing:
    """Wraps the program's gateway: the stretch holding ``marker`` fails with ``error``; any
    other goes to the stand-in. Counts the requests for the failing stretch."""

    def __init__(self, gateway, marker: str, error: Exception):
        self.gateway, self.marker, self.error, self.calls = gateway, marker, error, 0

    def admission(self):
        return self.gateway.admission()

    def compress(self, model: str, instructions: str, stretch: str) -> str:
        if self.marker in stretch:
            self.calls += 1
            raise self.error
        return self.gateway.compress(model, instructions, stretch)


def _two_rooms(run_):
    second = run_.alice.create_room("second")
    run_.alice.join(second)
    compact_rooms(run_.node, "thor-compact", [run_.room, second])
    post_many(run_, 8)
    for i in range(8):
        run_.alice.post(second, f"second room {i}")
    return second


@pytest.mark.parametrize(
    "error, said",
    [(GatewayError("the gateway answered 503"), "503"), (RuntimeError("not"), "RuntimeError")],
)
def test_a_failing_room_is_bounded_and_the_rooms_after_it_are_compacted(error, said) -> None:
    with compact_run() as run_:
        second = _two_rooms(run_)
        compactor = run_.compactor(keep=2)
        clock = compactor.attempts.clock = Clock()
        failing = compactor.gateway = Failing(compactor.gateway, "message number 0", error)
        assert compactor.step() == "failed"
        assert len(run_.compactions(second)) == 1  # the room after it was compacted
        for _ in range(4):
            compactor.step()
        assert failing.calls == 1  # within its backoff: never sent again
        for _ in range(attempts.MOST + 3):
            clock.now += attempts.CAP_S
            compactor.step()
        assert failing.calls == attempts.MOST  # then set aside
        assert run_.compactions() == []
        assert compactor.state()["set_aside"] == 1
        assert any(said in line for line in run_.lines)
        assert all("message number" not in line for line in run_.lines)


def test_the_operator_s_ask_tries_a_room_set_aside_again() -> None:
    from culture_chat.compact import asks

    with compact_run() as run_:
        post_many(run_, 8)
        compactor = run_.compactor(keep=2)
        clock = compactor.attempts.clock = Clock()
        failing = compactor.gateway = Failing(
            compactor.gateway, "message number 0", GatewayError("the gateway answered 503")
        )
        for _ in range(attempts.MOST + 2):
            clock.now += attempts.CAP_S
            compactor.step()
        assert failing.calls == attempts.MOST
        compactor.gateway = failing.gateway
        assert asks.ask(run_.asks_dir, run_.room, "operator")
        assert compactor.step() == "done"
        assert len(run_.compactions()) == 1


def test_an_answer_with_no_text_is_not_sent_again_at_once() -> None:
    with compact_run() as run_:
        post_many(run_, 8)
        run_.fake.chat_text = "   "
        compactor = run_.compactor(keep=2)
        compactor.attempts.clock = Clock()
        for _ in range(5):
            compactor.step()
        assert run_.fake.counts.chats == 1
        assert run_.compactions() == []


def test_a_permanent_refusal_holds_for_its_stretch_whatever_comes_after() -> None:
    with compact_run() as run_:
        post_many(run_, 8)
        run_.fake.chat_status = 400
        compactor = run_.compactor(keep=2, request=Budget(3, 100_000))  # the oldest 3
        compactor.step()
        for i in range(4):
            run_.alice.post(run_.room, f"one more {i}")
            compactor.step()
        assert run_.fake.counts.chats == 1


@pytest.mark.parametrize("status", [404, 401])
def test_no_route_for_the_model_counts_nothing_and_keeps_the_ask(status: int) -> None:
    from culture_chat.compact import asks
    from culture_chat.compact import main as program

    with compact_run() as run_:
        post_many(run_, 8)
        run_.fake.chat_status = status
        # A budget the room is under: only the operator's ask can start a compaction.
        compactor = run_.compactor(budget=Budget(1000, 1_000_000), keep=2)
        clock = compactor.attempts.clock = Clock()
        assert asks.ask(run_.asks_dir, run_.room, "operator")
        tries = attempts.MOST + 3
        for _ in range(tries):
            assert compactor.step() == "failed"
            assert compactor.step() == "failed"  # within the pause: nothing is sent
            clock.now += program.PAUSE_MAX_S
        assert run_.fake.counts.chats == tries  # one request per pause, never one per pass
        assert compactor.state()["set_aside"] == 0
        assert compactor.attempts.refused == {}
        assert compactor.attempts.troubles == {}
        assert [ask.room for ask in asks.pending(run_.asks_dir)] == [run_.room]  # the ask waits
        assert sum(str(status) in line for line in run_.lines) == 1  # said once
        run_.fake.chat_status = 200
        assert compactor.step() == "done"  # and is served once the gateway answers
        assert len(run_.compactions()) == 1
        assert asks.pending(run_.asks_dir) == []


def test_the_pause_grows_is_shown_and_ends_with_a_pass_that_is_not_failed() -> None:
    from culture_chat.compact import main as program

    with compact_run() as run_:
        post_many(run_, 8)
        run_.fake.chat_status = 404
        compactor = run_.compactor(keep=2)
        clock = compactor.attempts.clock = Clock()
        waits = []
        for _ in range(6):
            compactor.step()
            waits.append(compactor.paused_until - clock.now)
            assert compactor.step() == "failed"  # paused
            assert "no route for the model" in compactor.state()["failing"]
            clock.now = compactor.paused_until
        assert waits == [30.0, 60.0, 120.0, 240.0, program.PAUSE_MAX_S, program.PAUSE_MAX_S]
        assert [line for line in run_.lines if "nothing is sent for" in line][:2] == [
            "nothing is sent for 30 s",
            "nothing is sent for 60 s",
        ]
        run_.fake.chat_status = 200
        assert compactor.step() == "done"
        assert compactor.pause_s == 0.0
        assert compactor.state()["failing"] is None


def test_a_long_outage_never_ends_the_program() -> None:
    """More passes than a doubled number can hold (2 ** 1024 is past a float)."""
    from culture_chat.compact import main as program

    with compact_run() as run_:
        post_many(run_, 8)
        compactor = run_.compactor(keep=2)
        clock = compactor.attempts.clock = Clock()
        failing = compactor.gateway = Failing(
            compactor.gateway, "message number 0", status_error(404)
        )
        for _ in range(1100):
            assert compactor.step() == "failed"
            clock.now = compactor.paused_until
        assert failing.calls == 1100
        assert compactor.pause_s == program.PAUSE_MAX_S
        compactor.gateway = failing.gateway
        assert compactor.step() == "done"


def test_a_pass_that_ends_another_way_starts_the_pause_over() -> None:
    with compact_run() as run_:
        post_many(run_, 8)
        compactor = run_.compactor(keep=2)
        clock = compactor.attempts.clock = Clock()
        for status, wait in [(404, 30.0), (404, 60.0), (503, 0.0), (404, 30.0)]:
            run_.fake.chat_status = status
            assert compactor.step() == "failed"
            assert compactor.pause_s == wait
            clock.now = max(compactor.paused_until, clock.now) + attempts.FIRST_S


def test_a_member_not_verified_yet_counts_nothing_and_keeps_the_ask() -> None:
    from culture_chat.compact import asks

    with compact_run() as run_:
        post_many(run_, 8)
        run_.fake.chat_status = 503
        run_.fake.refusal_body = (
            b'{"error": {"type": "role_unverified", "code": "role_unverified"}}'
        )
        compactor = run_.compactor(budget=Budget(1000, 1_000_000), keep=2)
        clock = compactor.attempts.clock = Clock()
        assert asks.ask(run_.asks_dir, run_.room, "operator")
        for _ in range(attempts.MOST + 3):
            assert compactor.step() == "failed"
            clock.now = compactor.paused_until
        assert compactor.attempts.troubles == {}
        assert compactor.state()["set_aside"] == 0
        assert "not verified yet" in compactor.state()["failing"]
        assert [ask.room for ask in asks.pending(run_.asks_dir)] == [run_.room]


def test_nothing_to_compact_is_said_once_until_the_load_changes() -> None:
    with compact_run() as run_:
        post_many(run_, 8)
        compactor = run_.compactor(keep=30, budget=Budget(5, 100_000))
        for _ in range(3):
            compactor.step()
        assert sum("nothing to compact" in line for line in run_.lines) == 1
        run_.alice.post(run_.room, "one more")
        compactor.step()
        assert sum("nothing to compact" in line for line in run_.lines) == 2
        assert run_.fake.counts.chats == 0


def test_a_crash_is_written_as_a_crash(tmp_path, monkeypatch) -> None:
    import threading

    from culture_chat.compact import main

    def boom(_self):
        raise RuntimeError("a fault")

    monkeypatch.setattr(main.Compactor, "step", boom)
    settings = Settings(tmp_path / "none.sock", "thor-compact", "c", "k", state=tmp_path)
    stop = threading.Event()
    with pytest.raises(RuntimeError):
        run(settings, lambda _line: None, stop)
    doc = read(tmp_path, COMPACT_FILE)
    assert doc is not None
    assert doc["crashed"] == "RuntimeError"
    assert doc.get("stopped") is not True


def test_a_model_answer_with_a_lone_surrogate_is_stored_cleaned() -> None:
    with compact_run() as run_:
        post_many(run_, 8)
        run_.fake.chat_text = "the gist\ud800 and \u202ereversed"
        assert run_.compactor(keep=2).step() == "done"
        (compaction,) = run_.compactions()
        assert compaction["data"]["text"] == "the gist\ufffd and reversed"
