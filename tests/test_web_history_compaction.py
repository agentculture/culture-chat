"""Which messages a compaction's marker stands for on a room's page (review item 1 and 2).

Pure: the page's :class:`~culture_chat.web.history.History` is fed events as a replay gives
them, with the page's default settings (a page keeps the latest ``LIMIT`` events). A marker
stands for exactly the top-level messages whose place is from the compaction's ``first`` to its
``last`` in display order, decided from the messages' own places, never from the compaction's.
"""

from __future__ import annotations

from culture_chat.compact.load import Context
from culture_chat.web.history import LIMIT, History, cursor, in_room, parse_cursor

ROOM = "thor.0ABCDEFGHJKMNPQRSTVWXYZ01.1"
EPOCH = "thor.0ABCDEFGHJKMNPQRSTVWXYZ01"


def msg(i: int, wall: int | None = None, thread: str | None = None) -> dict:
    data = {"text": f"m{i}", **({"thread": thread} if thread else {})}
    return {"type": "message.post", "id": f"{EPOCH}.{i + 10}", "room": ROOM,
            "hlc": {"wall_ms": wall if wall is not None else 1000 + i, "logical": 0},
            "sender": {"kind": "agent", "id": "thor-alice"}, "data": data}  # fmt: skip


def compaction(first: str, last: str, wall: int = 900_000) -> dict:
    return {"type": "room.compaction", "id": f"{EPOCH}.99999", "room": ROOM,
            "hlc": {"wall_ms": wall, "logical": 0}, "sender": {"kind": "agent", "id": "c"},
            "data": {"first": first, "last": last, "model": "m", "text": "sum"}}  # fmt: skip


def texts(history: History) -> list[str]:
    return [e["data"]["text"] for e in history.shown() if e["type"] == "message.post"]


def test_a_room_past_the_page_s_limit_shows_the_messages_after_the_stretch() -> None:
    history = History(ROOM, in_room)
    posts = [msg(i) for i in range(2 * LIMIT + 1)]  # 401 messages
    for event in posts:
        history.add(event)
    marker = compaction(posts[0]["id"], posts[LIMIT - 1]["id"])  # the oldest 200
    history.add(marker)
    shown = texts(history)
    assert shown[-1] == "m400"
    assert "m202" in shown  # m201 left the page's window when the marker came; never moved
    assert len(shown) == LIMIT - 1
    assert history.marker(marker["id"]).count == LIMIT
    assert history.marker(marker["id"]).resolved
    assert history.context.load.messages == LIMIT + 1


def test_a_last_that_is_a_thread_reply_moves_nothing_and_the_marker_says_so() -> None:
    history = History(ROOM, in_room)
    posts = [msg(i) for i in range(5)]
    reply = msg(5, thread=posts[0]["id"])
    for event in [*posts, reply]:
        history.add(event)
    marker = compaction(posts[0]["id"], reply["id"])
    history.add(marker)
    assert texts(history) == [f"m{i}" for i in range(5)]
    assert not history.marker(marker["id"]).resolved
    assert history.context.load.messages == 5


def test_a_compaction_that_arrives_before_one_of_its_messages_takes_it_when_it_comes() -> None:
    history = History(ROOM, in_room)
    posts = [msg(i) for i in range(6)]
    for event in posts[:2]:
        history.add(event)
    marker = compaction(posts[0]["id"], posts[3]["id"])
    history.add(marker)  # its last (m3) is not held yet
    assert not history.marker(marker["id"]).resolved
    for event in posts[2:]:
        history.add(event)
    assert history.marker(marker["id"]).resolved
    assert texts(history) == ["m4", "m5"]
    assert history.marker(marker["id"]).count == 4


def test_a_late_message_inside_a_stretch_shows_with_its_marker_and_stays_in_the_context() -> None:
    history = History(ROOM, in_room)
    posts = [msg(i, wall=1000 + 10 * i) for i in range(6)]
    for event in posts:
        history.add(event)
    marker = compaction(posts[0]["id"], posts[3]["id"])
    history.add(marker)
    late = msg(50, wall=1015)  # its place is between m1 and m2
    history.add(late)
    assert texts(history) == ["m4", "m5"]
    assert history.marker(marker["id"]).count == 5
    context: Context = history.context
    assert [e.id for e in context.tail if e.late] == [late["id"]]
    assert late["id"] not in [e.id for e in context.stretch(keep=0, most=100, most_chars=10**6)]


def test_a_cursor_names_a_place_and_nothing_else() -> None:
    place = (1000, 2, "thor", "0ABCDEFGHJKMNPQRSTVWXYZ01", 12)
    assert parse_cursor(cursor(place)) == place
    assert parse_cursor("1000.2.thor") is None
    assert parse_cursor("1000.2.th/or.EPOCH.12") is None
