"""The embed program on failures of one message, of the gateway, and of itself.

A failure of one message (an answer it cannot use, a 5xx for that input only, the database
refusing its vector) never holds the queue: the others are embedded, the message is tried again
after a wait, and after ``retry.MAX_ATTEMPTS`` it is set aside, counted in the status document,
and tried again after ``retry.ASIDE_RETRY_S`` or a restart. A failure of the gateway as a whole
counts nothing against any message. An unexpected error ends a pass, never the program, and a
crash is written as one. A real node, the test database as the embed role, a stand-in gateway.
"""

from __future__ import annotations

import threading

import pytest

from culture_chat.embed import main as embed_main
from culture_chat.embed import retry
from culture_chat.embed.main import Embedder
from culture_chat.embed.vectors import VectorRefused
from culture_chat.observe.files import EMBED_FILE, read
from tests.server_support import short_dir
from tests.test_embed_program import TEXTS, Run, _post_all, run  # noqa: F401 (the fixture)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def scene(run: Run) -> Run:  # noqa: F811 (the fixture imported above)
    return run


def _ledgered(embedder: Embedder) -> Clock:
    clock = Clock()
    embedder.ledger.clock = clock
    return clock


def _ids(scene: Run) -> list[str]:
    return [row[0] for row in scene.stored()]


def test_one_failing_message_holds_nothing_and_is_set_aside(scene: Run) -> None:
    first, *others = _post_all(scene)
    scene.fake.status_for = {TEXTS[0]: 500}
    with scene.embedder() as embedder:
        clock = _ledgered(embedder)
        embedder.step()
        assert _ids(scene) == sorted(others)
        for _ in range(retry.MAX_ATTEMPTS - 1):
            clock.now += retry.BACKOFF_MAX_S
            embedder.step()
        document = embedder.document()
    assert [m.id for m in embedder.queue] == []
    assert list(embedder.ledger.aside) == [first]
    assert document["set_aside"] == 1
    assert scene.fake.counts.embeddings == len(TEXTS) + retry.MAX_ATTEMPTS - 1
    joined = "\n".join(scene.lines)
    assert f"message {first}" in joined
    assert "set aside" in joined
    assert all(text not in joined for text in TEXTS)


def test_a_message_waits_before_it_is_tried_again(scene: Run) -> None:
    _post_all(scene)
    scene.fake.status_for = {TEXTS[0]: 500}
    with scene.embedder() as embedder:
        clock = _ledgered(embedder)
        embedder.step()
        embedder.step()  # within the wait: not sent again
        assert scene.fake.counts.embeddings == len(TEXTS)
        clock.now += retry.BACKOFF_S
        embedder.step()
    assert scene.fake.counts.embeddings == len(TEXTS) + 1


def test_a_refused_message_is_set_aside_at_once(scene: Run) -> None:
    first, *_ = _post_all(scene)
    scene.fake.status_for = {TEXTS[0]: 422}
    with scene.embedder() as embedder:
        embedder.step()
    assert list(embedder.ledger.aside) == [first]
    assert len(scene.stored()) == len(TEXTS) - 1


@pytest.mark.parametrize("status", [429, 503, 404, 401])
def test_a_failing_gateway_counts_nothing_against_a_message(scene: Run, status: int) -> None:
    _post_all(scene)
    scene.fake.embed_status = status
    with scene.embedder() as embedder:
        clock = _ledgered(embedder)
        for _ in range(retry.MAX_ATTEMPTS * 3):
            clock.now += retry.BACKOFF_MAX_S
            embedder.step()
        assert embedder.ledger.aside == {}
        assert len(embedder.queue) == len(TEXTS)
        assert embedder.failing is not None
        scene.fake.embed_status = 200
        embedder.step()
    assert len(scene.stored()) == len(TEXTS)


def test_one_message_waiting_on_an_unverified_member_is_not_set_aside(scene: Run) -> None:
    """One message is fewer than the streak that reads a 5xx as the gateway failing."""
    scene.alice.post(scene.named, TEXTS[0])
    scene.fake.embed_status = 503
    scene.fake.refusal_body = b'{"error": {"code": "role_unverified"}}'
    with scene.embedder() as embedder:
        clock = _ledgered(embedder)
        for _ in range(retry.MAX_ATTEMPTS * 3):
            clock.now += retry.BACKOFF_MAX_S
            embedder.step()
        assert embedder.ledger.aside == {}
        assert embedder.ledger.tries == {}
        assert "not verified yet" in embedder.failing
        scene.fake.embed_status = 200
        embedder.step()
    assert len(scene.stored()) == 1


def test_a_vector_the_database_refuses_is_that_messages_failure(scene: Run) -> None:
    first, *others = _post_all(scene)
    with scene.embedder() as embedder:
        write = embedder.vectors.write

        def refusing(message_id, *args):
            if message_id == first:
                raise VectorRefused("the chat database failed: value out of range")
            write(message_id, *args)

        embedder.vectors.write = refusing
        embedder.step()
    assert _ids(scene) == sorted(others)
    assert [m.id for m in embedder.queue] == [first]


def test_a_set_aside_message_is_tried_again_after_the_long_wait(scene: Run) -> None:
    first, *_ = _post_all(scene)
    scene.fake.status_for = {TEXTS[0]: 400}
    with scene.embedder() as embedder:
        clock = _ledgered(embedder)
        embedder.step()
        assert list(embedder.ledger.aside) == [first]
        scene.fake.status_for = {}
        clock.now += retry.ASIDE_RETRY_S
        embedder.step()
    assert len(scene.stored()) == len(TEXTS)
    assert embedder.ledger.aside == {}


def test_a_restart_reads_on_and_tries_a_set_aside_message_again(scene: Run) -> None:
    first, *_ = _post_all(scene)
    scene.fake.status_for = {TEXTS[0]: 400}
    with short_dir() as state:
        with scene.embedder(state=state) as embedder:
            embedder.step()
        assert (state / "embed-positions.json").stat().st_mode & 0o777 == 0o600
        scene.fake.status_for = {}
        with scene.embedder(state=state) as again:
            again.step()
            later = scene.alice.post(scene.named, "one more")
            again.step()
    assert len(scene.stored()) == len(TEXTS) + 1
    assert scene.fake.counts.embeddings == len(TEXTS) + 2  # the set-aside one and the new one
    assert later in _ids(scene)


def test_an_unexpected_error_fails_the_pass_not_the_program(scene: Run) -> None:
    _post_all(scene)
    with scene.embedder() as embedder:

        def broken(_room: int):
            raise KeyError("id")

        embedder.follower.read = broken
        assert embedder.step() == "failed"
        assert embedder.step() == "failed"
        document = embedder.document()
    assert document["failed_passes"] == 2
    assert sum("KeyError" in line for line in scene.lines) == 1


def test_a_crash_is_written_as_a_crash(scene: Run, monkeypatch) -> None:
    def crash(_self) -> str:
        raise SystemExit(3)

    monkeypatch.setattr(Embedder, "step", crash)
    with short_dir() as state:
        settings = scene.embedder(state=state).settings
        with pytest.raises(SystemExit):
            embed_main.run(settings, scene.lines.append, threading.Event())
        written = read(state, EMBED_FILE)
    assert written["crashed"] == "SystemExit"
    assert written["stopped"] is True
