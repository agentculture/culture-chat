"""How the embed program reads its rooms: a replay as a stream, in bounded passes, kept on disk.

A replay is read frame by frame with a deadline per batch of events, not per replay; a pass that
takes its fill stops there and the next one reads on from the last event taken (never from the
start); one room that cannot be read does not stop the others; the positions survive a restart
in a 0600 file. A real node for the end-to-end cases.
"""

from __future__ import annotations

import json
import threading

import pytest

from culture_chat.embed import follow
from culture_chat.embed.follow import Follower, _Reader
from culture_chat.embed.positions import POSITIONS_FILE, Positions
from culture_chat.server.accounts import Accounts
from tests.server_support import connect, running_node, short_dir

EMBED = "thor-embed"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _scripted(frames: list[dict], clock: Clock, step: float) -> _Reader:
    """A reader whose node sends ``frames``, each ``step`` seconds after the one before."""
    reader = _Reader.__new__(_Reader)
    queue = list(frames)
    arrives: list[float] = []  # when the next frame arrives, once asked for

    def read(deadline):
        if not arrives:
            arrives.append(clock.now + step)
        if arrives[0] > deadline:
            clock.now = deadline
            raise TimeoutError("no frame from the node in time")
        clock.now = arrives.pop()
        return queue.pop(0)

    reader._write = lambda _frame: None
    reader._read = read
    return reader


def _events(count: int) -> list[dict]:
    frames = [{"frame": "event", "position": i, "event": {"id": f"e{i}"}} for i in range(1, count)]
    return frames + [{"frame": "caught_up", "position": count}]


def test_the_deadline_is_per_batch_of_events_not_per_replay(monkeypatch) -> None:
    clock = Clock()
    monkeypatch.setattr(follow.time, "monotonic", clock)
    monkeypatch.setattr(follow, "BATCH", 3)
    reader = _scripted(_events(40), clock, step=1.0)  # 40 s in all, 3 s per batch of 3
    frames = list(reader.replay("thor.r.1", 0, seconds=5.0))
    assert frames[-1] == {"frame": "caught_up", "position": 40}
    assert len(frames) == 40


def test_a_batch_that_does_not_come_in_time_is_a_timeout(monkeypatch) -> None:
    clock = Clock()
    monkeypatch.setattr(follow.time, "monotonic", clock)
    monkeypatch.setattr(follow, "BATCH", 3)
    reader = _scripted(_events(40), clock, step=2.0)  # 6 s per batch of 3
    with pytest.raises(TimeoutError):
        list(reader.replay("thor.r.1", 0, seconds=5.0))


def test_a_stop_ends_a_replay_without_caught_up() -> None:
    stop = threading.Event()
    stop.set()
    reader = _scripted(_events(5), Clock(), step=0.0)
    assert list(reader.replay("thor.r.1", 0, seconds=5.0, stop=stop)) == []


@pytest.fixture
def rooms():
    with (
        running_node(agents=("thor-alice", EMBED)) as node,
        connect(node, "thor-alice") as alice,
    ):
        first, second = alice.create_room("first"), alice.create_room("second")
        alice.join(first)
        alice.join(second)
        Accounts(node.state / "accounts.json").set_embed(EMBED, [first, second])
        yield node, alice, first, second


def _follower(node, positions: Positions | None = None, lines: list | None = None) -> Follower:
    log = (lines if lines is not None else []).append
    return Follower(node.socket, EMBED, node.secrets[EMBED], positions=positions, log=log)


def test_each_pass_reads_on_from_the_last_event_taken(rooms, monkeypatch) -> None:
    node, alice, first, _second = rooms
    posted = [alice.post(first, f"message {i}") for i in range(25)]
    asked: list[int] = []
    replay = _Reader.replay

    def recorded(self, room, after, seconds, stop=None):
        asked.append(after)
        return replay(self, room, after, seconds, stop)

    monkeypatch.setattr(_Reader, "replay", recorded)
    follower = _follower(node)
    taken = [follower.read(10), follower.read(10), follower.read(10)]
    assert [m.id for m in taken[0] + taken[1] + taken[2]] == posted
    assert [len(t) for t in taken] == [10, 10, 5]
    assert asked[0] == 0
    assert taken[0][-1].position in asked  # the second pass starts after the tenth message


def test_a_room_that_cannot_be_read_does_not_stop_the_others(rooms, monkeypatch) -> None:
    node, alice, first, second = rooms
    alice.post(first, "in the first room")
    kept = alice.post(second, "in the second room")
    replay = _Reader.replay

    def failing(self, room, after, seconds, stop=None):
        if room == first:
            raise TimeoutError("no frame from the node in time")
        return replay(self, room, after, seconds, stop)

    monkeypatch.setattr(_Reader, "replay", failing)
    lines: list[str] = []
    follower = _follower(node, lines=lines)
    assert [m.id for m in follower.read(100)] == [kept]
    assert [m.id for m in follower.read(100)] == []
    assert follower.failed_rooms == {first: "TimeoutError"}
    assert sum(first in line for line in lines) == 1  # said once while it lasts


def test_positions_survive_a_restart_in_a_private_file(rooms) -> None:
    node, alice, first, _second = rooms
    ids = [alice.post(first, f"message {i}") for i in range(4)]
    with short_dir() as state:
        positions = Positions(state)
        taken = _follower(node, positions).read(100)
        positions.save({first: taken[2].position - 1})  # the last two not embedded yet
        path = state / POSITIONS_FILE
        mode = path.stat().st_mode & 0o777
        again = _follower(node, Positions(state)).read(100)
    assert mode == 0o600
    assert [m.id for m in again] == ids[2:]


def test_an_unreadable_positions_file_reads_from_the_start() -> None:
    with short_dir() as state:
        (state / POSITIONS_FILE).write_text("{not json")
        lines: list[str] = []
        positions = Positions(state, lines.append)
        (state / POSITIONS_FILE).write_text(json.dumps({"rooms": {"a": 5, "b": -1, "c": True}}))
        kept = Positions(state).rooms
    assert positions.rooms == {}
    assert len(lines) == 1
    assert kept == {"a": 5}
