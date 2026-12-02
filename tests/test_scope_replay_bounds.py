"""What bounds the events kept aside for a ``scope_added`` replay (design record Decision 7).

Keeping one more event costs the same however many are kept (counted in SQLite's virtual
machine steps, not wall time); a large admission gives the event loop back in batches; one
neighbour may keep only its share; a kept event never admitted is dropped after
``replay.KEEP_FOR_MS``, at start as well.
"""

from __future__ import annotations

import asyncio

import pytest

from culture_chat.federation import checks, replay
from culture_chat.store.ids import order_key, raw_json
from tests.scope_support import agent, listed, new_world

OWNER = agent("odin-owner")


@pytest.fixture
def world(tmp_path):
    clock = [1_800_000_000_000]
    w = new_world(tmp_path, now=lambda: clock[0])
    w["clock"] = clock
    yield w
    w["node"].store.close()


def _kept_room(w, posts: int) -> tuple[dict, list[dict]]:
    """A room of odin's that leaves thor out, kept aside with ``posts`` messages."""
    create = w["odin"].event("room.create", OWNER, {"name": "w", "scope": listed("odin")}, at=0)
    w["store"].hold(create, create["id"], "odin")
    events = [
        w["odin"].event("message.post", OWNER, {"text": f"m{i}"}, create["id"], at=1 + i)
        for i in range(posts)
    ]
    return create, events


def _bulk_hold(store, room: str, count: int, start: int) -> None:
    """``count`` rows kept for ``room`` in one transaction (fast set-up; not the path tested)."""
    rows = [(f"odin.X.{start + i}", room, "odin", f"{start + i:020d}", "{}") for i in range(count)]
    store._conn.execute("BEGIN")  # the store's connection commits each statement otherwise
    store._conn.executemany("INSERT INTO scope_held VALUES (?, ?, ?, ?, ?)", rows)
    store._conn.executemany("INSERT INTO scope_held_since VALUES (?, 0)", [(r[0],) for r in rows])
    store._conn.execute("COMMIT")
    store._kept = None  # counted again from the table on the next read, as after an open


def _steps(store, call) -> int:
    """SQLite virtual machine steps taken by ``call``: the rows it reads and writes."""
    steps = [0]

    def tick() -> int:
        steps[0] += 1
        return 0

    store._conn.set_progress_handler(tick, 1)
    try:
        call()
    finally:
        store._conn.set_progress_handler(None, 1)
    return steps[0]


def _keep_one(w, event: dict) -> None:
    refused = checks.NoRoom("unknown_room", "")
    room = replay.keepable(w["store"], event, refused, {event["room"]}, "odin")
    assert room == event["room"]
    w["store"].hold(event, room, "odin")


def test_keeping_one_more_event_costs_the_same_however_many_are_kept(world):
    store = world["store"]
    create, events = _kept_room(world, 2)
    _bulk_hold(store, create["id"], 10, 0)
    store.held_count()
    few = _steps(store, lambda: _keep_one(world, events[0]))
    _bulk_hold(store, create["id"], 20_000, 10)
    store.held_count()  # the counts are loaded once, then kept in memory
    many = _steps(store, lambda: _keep_one(world, events[1]))
    assert store.held_count() == 1 + 10 + 20_000 + 2
    assert many <= few + 5  # equal but for a step or two: no read grows with the number kept


def test_admitting_a_large_room_gives_the_event_loop_back_in_batches(world, monkeypatch):
    monkeypatch.setattr(replay, "ADMIT_BATCH", 20)
    create, events = _kept_room(world, 200)
    for event in events:
        world["store"].hold(event, create["id"], "odin")
    widen = world["odin"].event(
        "room.scope", OWNER, {"scope": listed("odin", "thor")}, create["id"], at=900
    )
    world["store"].hold(widen, create["id"], "odin")

    async def admit_with_a_ticker() -> tuple[list[str], int]:
        ticks, done = [0], asyncio.Event()

        async def ticker() -> None:
            while not done.is_set():
                ticks[0] += 1
                await asyncio.sleep(0)

        task = asyncio.create_task(ticker())
        stored = await replay.admit(world["node"], create["id"], world["trust"], print)
        done.set()
        await task
        return stored, ticks[0]

    stored, ticks = asyncio.run(admit_with_a_ticker())
    assert stored == [create["id"], widen["id"], *(e["id"] for e in events)]
    assert ticks >= 200 // 20  # the loop ran at least once per batch
    assert world["store"].held_count() == 0


def test_one_neighbour_keeps_only_its_share(world):
    store = world["store"]
    assert replay.neighbour_cap(world["trust"]) == replay.MAX_HELD // 2
    create, events = _kept_room(world, 3)
    room = create["id"]
    refused = checks.NoRoom("unknown_room", "")
    for event in events[:2]:
        assert replay.keepable(store, event, refused, {room}, "loki", cap=2) == room
        store.hold(event, room, "loki")
    assert replay.keepable(store, events[2], refused, {room}, "loki", cap=2) is None
    assert replay.keepable(store, events[2], refused, {room}, "odin", cap=2) == room
    assert (store.held_count("loki"), store.held_count("odin")) == (2, 1)


def test_an_event_of_a_room_whose_pass_is_not_open_is_not_kept(world):
    create, events = _kept_room(world, 1)
    refused = checks.NoRoom("unknown_room", "")
    assert replay.keepable(world["store"], events[0], refused, set(), "odin") is None


def test_kept_events_never_admitted_are_dropped_after_their_age(world):
    store, clock = world["store"], world["clock"]
    create, events = _kept_room(world, 2)
    clock[0] += replay.KEEP_FOR_MS // 2
    store.hold(events[0], create["id"], "odin")  # kept later: younger
    clock[0] += replay.KEEP_FOR_MS // 2 + 1
    assert store.expire_held(replay.KEEP_FOR_MS) == 1  # the creation only
    assert [ev["id"] for ev, _ in store.held(create["id"])] == [events[0]["id"]]
    clock[0] += replay.KEEP_FOR_MS
    assert store.expire_held(replay.KEEP_FOR_MS) == 1
    assert (store.held_count(), store.held_rooms()) == (0, [])


def test_a_kept_event_without_a_time_is_judged_by_age_from_the_first_check(world):
    store, clock = world["store"], world["clock"]
    event = world["odin"].event("message.post", OWNER, {"text": "x"}, "odin.X.1", at=1)
    with store._conn:  # as a build without scope_held_since kept it
        store._conn.execute(
            "INSERT INTO scope_held VALUES (?, 'odin.X.1', 'odin', ?, ?)",
            (event["id"], order_key(event), raw_json(event)),
        )
    assert store.expire_held(replay.KEEP_FOR_MS) == 0
    clock[0] += replay.KEEP_FOR_MS + 1
    assert store.expire_held(replay.KEEP_FOR_MS) == 1
