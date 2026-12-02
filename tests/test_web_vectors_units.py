"""The drawing's memory and paging in the web program, without a browser.

Rows written in one microsecond never stop the cursor: it is a (time, id) pair, so each part of
an answer starts after the last row of the one before. What a person's replay returned is kept
per browser session and room, bounded in number and time, and the next call asks the node only
from the position reached. A room over the cap says how many older messages are not drawn.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager

import psycopg

from culture_chat.web import vectors as vx
from tests.db_roles_support import vector_text


class Pool:
    def __init__(self, dsn: str):
        self.dsn = dsn

    @contextmanager
    def connection(self):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            yield conn


def test_rows_of_one_microsecond_are_paged_through_to_the_end(pg_conn, pg_dsn, monkeypatch):
    ids = [f"thor.m.{i}" for i in range(1, 8)]
    for i, message_id in enumerate(ids):
        pg_conn.execute(
            "INSERT INTO vectors (message_id, room, embedding, model, created_at) "
            "VALUES (%s, 'thor.r.1', %s, 'gemma2-embed', timestamptz '2026-12-02 10:00:00+00')",
            (message_id, vector_text(i / 10)),
        )
    monkeypatch.setattr(vx, "MAX_ROWS", 3)
    seen = vx.Seen()
    for message_id in ids:
        seen.add(message_id)
    reader, cursor, got, parts = vx.VectorReader(Pool(pg_dsn)), (0, ""), [], 0
    while True:
        answer = asyncio.run(reader.answer("thor.r.1", seen, cursor))
        got += answer["ids"]
        parts += 1
        assert parts <= 5
        if not answer["more"]:
            break
        assert vx.parse_cursor(answer["cursor"]) != cursor
        cursor = vx.parse_cursor(answer["cursor"])
    assert got == sorted(ids)
    assert parts == 3


def test_a_cursor_is_microseconds_and_an_id_and_is_bounded() -> None:
    assert vx.parse_cursor("0") == (0, "")
    assert vx.parse_cursor("1764669600000000~thor.m.1") == (1764669600000000, "thor.m.1")
    assert vx.parse_cursor("9999999999999999") == (vx.MAX_SINCE, "")
    assert vx.parse_cursor("10000000000000000") is None
    assert vx.parse_cursor("12~") is None
    assert vx.parse_cursor("-1") is None


class Session:
    def __init__(self, on_event, log, asked):
        self.on_event, self.log, self.asked = on_event, log, asked

    async def subscribe(self, rooms, after):
        self.asked.append(after)
        for position, message_id in self.log:
            if position > after:
                event = {"room": rooms[0], "type": "message.post", "id": message_id}
                self.on_event({"position": position, "event": event})
        return self.log[-1][0] if self.log else 0

    async def close(self):
        return None


class People:
    def __init__(self):
        self.log: list[tuple[int, str]] = []
        self.asked: list[int] = []

    async def reader(self, _email, on_event):
        return Session(on_event, self.log, self.asked)


def test_a_poll_asks_the_node_only_from_the_position_reached() -> None:
    people, seen = People(), vx.Seen()
    people.log = [(1, "m1"), (2, "m2")]
    asyncio.run(vx.visible_messages(people, "ann@example.com", "thor.r.1", seen))
    people.log.append((5, "m3"))
    asyncio.run(vx.visible_messages(people, "ann@example.com", "thor.r.1", seen))
    assert people.asked == [0, 2]
    assert list(seen.ids) == ["m1", "m2", "m3"]
    assert seen.position == 5


def test_a_room_over_the_cap_says_how_many_are_not_drawn(monkeypatch) -> None:
    monkeypatch.setattr(vx, "MAX_IDS", 3)
    seen = vx.Seen()
    for i in range(5):
        seen.add(f"m{i}")
    seen.add("m4")  # already held: counted once
    reader = vx.VectorReader(None)
    reader._read = lambda *_args: []
    answer = asyncio.run(reader.answer("thor.r.1", seen, (0, "")))
    assert list(seen.ids) == ["m2", "m3", "m4"]
    assert seen.not_drawn == 2
    assert (answer["not_drawn"], answer["messages"]) == (2, 3)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_what_is_kept_is_bounded_in_number_and_time(monkeypatch) -> None:
    monkeypatch.setattr(vx, "MAX_SEEN", 2)
    clock = Clock()
    state = vx.VectorState(clock)
    first = state.take(("s1", "r"))
    first.position = 7
    state.take(("s2", "r"))
    state.take(("s3", "r"))  # past the bound: the least recently used goes
    assert ("s1", "r") not in state.seen
    kept = state.take(("s3", "r"))
    clock.now += vx.SEEN_FOR_S
    assert state.take(("s3", "r")) is not kept  # forgotten after its time
    assert len(state.seen) == 1


def test_one_person_is_held_to_the_call_limit() -> None:
    clock = Clock()
    state = vx.VectorState(clock)
    waits = [state.calls.wait("ann@example.com") for _ in range(vx.CALLS + 1)]
    clock.now += vx.CALLS_WINDOW_S
    assert waits[:-1] == [0] * vx.CALLS
    assert waits[-1] >= 1
    assert state.calls.wait("ann@example.com") == 0
    assert state.calls.wait("bob@example.com") == 0
