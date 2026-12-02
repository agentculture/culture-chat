"""The five query frames of client protocol 2: ``rooms``, ``members``, ``threads``, ``presence``
and ``peers`` (design record Decision 5, ``docs/protocol/client-v2.md`` "Queries").

Every answer is a page: at most ``limit`` items (100 by default, 200 at most), in the order of a
key, with ``next`` (a key of the last item, to send back as ``after``) only while more follow.
What the asker may see is decided by the functions delivery and the send rules use, never a
second copy of the rule:

- a room: :func:`culture_chat.server.access.may_see` (``Reach.room_ok``), the test of every
  send, subscribe and delivery; a room the asker may not see is answered exactly as a room
  that does not exist (``not_permitted``, the same detail), as ``subscribe`` answers it;
- whether the asker may write in a room (``writable``): :func:`culture_chat.server.access.may_send`
  (``Reach.send_ok``), the test of every send;
- presence: :meth:`culture_chat.server.delivery.Subscription.sees_presence`, the test that
  decides which ``presence.update`` events a session is sent.

Cost. Every read is a synchronous SQLite read on the event loop, one indexed range read of at
most ``limit + 1`` rows (a room's members, a room's thread roots, a window of the presence
table) or a scan of the rooms' keys in chunks of :data:`CHUNK` that yields to the loop between
chunks. A person or personal agent with at most :data:`CHUNK` granted rooms is answered from
those rooms instead (a few reads of each), never a scan of every room on the node. A page is
trimmed so that its line stays under :data:`ANSWER_BYTES` (the frame limit is 1 MiB), and a
client cannot make the node build a larger answer.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from culture_chat.server import access, delivery
from culture_chat.server.rules import Refusal
from culture_chat.store.ids import order_key

if TYPE_CHECKING:
    from culture_chat.server.session import Session

DEFAULT_LIMIT = 100
MAX_LIMIT = 200
#: Rows read per statement while scanning for what the asker may see.
CHUNK = 500
#: The most bytes a page's line may hold (the frame limit is 1 MiB, 1048576 with the newline).
ANSWER_BYTES = 1_000_000

Item = tuple[dict[str, Any], str]  # an item of an answer and the cursor that follows it


async def answer(session: Session, frame: dict[str, Any]) -> dict[str, Any]:
    """The answer frame for a query frame already checked against the contract."""
    kind = frame["frame"]
    limit = frame.get("limit", DEFAULT_LIMIT)
    after = frame.get("after")
    extra: dict[str, Any] = {}
    if kind == "rooms":
        found, more = await _rooms(session, after, limit)
    elif kind == "presence":
        found, more = await _presence(session, after, limit)
    elif kind == "peers":
        found, more = _peers(session, after, limit)
    else:
        room = frame["room"]
        _reach_room(session, room)
        extra = {"room": room}
        if kind == "members":
            found, more = _members(session, room, after, limit)
        else:
            found, more = _threads(session, room, after, limit, bool(frame.get("started")))
    return _page(f"{kind}_page", frame.get("request"), extra, kind, found, more)


def _reach_room(session: Session, room: str) -> None:
    """Refuse a room the session may not see exactly as one this node does not hold."""
    if not access.may_see(session, room):
        raise Refusal("not_permitted", "this session may not reach that room")
    if session.store.room(room) is None:
        raise Refusal("unknown_room", "this node holds no such room")


def _page(
    name: str,
    request: str | None,
    extra: dict[str, Any],
    key: str,
    found: list[Item],
    more: bool,
) -> dict[str, Any]:
    """The answer frame; items past :data:`ANSWER_BYTES` are left for the next page."""
    base: dict[str, Any] = {"frame": name}
    if request is not None:
        base["request"] = request
    base.update(extra)
    room = _size({**base, key: [], "next": "x" * 512})
    sizes = [_size(item) + 1 for item, _ in found]
    while found and room + sum(sizes) > ANSWER_BYTES:
        found.pop()
        sizes.pop()
        more = True
    base[key] = [item for item, _ in found]
    if more and found:
        base["next"] = found[-1][1]
    return base


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


async def _scan(
    read: Callable[[str | None], list[Any]],
    take: Callable[[Any], Item | None],
    after: str | None,
    limit: int,
) -> tuple[list[Item], bool]:
    """Chunks of rows from ``read(cursor)``, those ``take`` keeps, up to ``limit`` of them.

    Yields to the event loop between chunks. The second value is whether more were found.
    """
    kept: list[Item] = []
    cursor = after
    while True:
        rows = read(cursor)
        for row in rows:
            item = take(row)
            if item is not None:
                if len(kept) == limit:
                    return kept, True
                kept.append(item)
        if len(rows) < CHUNK:
            return kept, False
        cursor = rows[-1][1] if isinstance(rows[-1], tuple) else rows[-1]["key"]
        await asyncio.sleep(0)


async def _rooms(session: Session, after: str | None, limit: int) -> tuple[list[Item], bool]:
    store, me = session.store, session.participant

    def take(row: tuple[str, str]) -> Item | None:
        room_id, okey = row
        if not access.may_see(session, room_id):
            return None
        room = store.room(room_id)
        item: dict[str, Any] = {
            "id": room_id,
            "name": room["name"],
            "home": room["home"],
            "archived": room["archived"] is True,
            "joined": store.is_member(room_id, me),
            "writable": access.may_send(session, room_id),
        }
        for field in ("title", "topic"):
            if room[field] is not None:
                item[field] = room[field]
        return item, okey

    mine = access.granted(session)
    if mine is not None and len(mine) <= CHUNK:  # fewer than one chunk of the scan reads
        return _granted_rooms(session, mine, take, after, limit)
    return await _scan(lambda cursor: store.room_keys(cursor, CHUNK), take, after, limit)


def _granted_rooms(
    session: Session,
    mine: set[str],
    take: Callable[[tuple[str, str]], Item | None],
    after: str | None,
    limit: int,
) -> tuple[list[Item], bool]:
    """The ``rooms`` page from the asker's granted rooms: the same rows as the scan of every
    room (``room_keys``: id and display-order key, after ``after``, in that order), each kept
    or not by the same ``take``, so the answer and its cursor are the scan's. A grant for a
    room this node does not hold is skipped, as the scan never meets it."""
    rows = []
    for room_id in mine:
        held = session.store.get(room_id)
        if held is None or session.store.room(room_id) is None:
            continue
        okey = order_key(held.event)
        if okey > (after or ""):
            rows.append((room_id, okey))
    rows.sort(key=lambda row: row[1])
    kept: list[Item] = []
    for row in rows:
        item = take(row)
        if item is None:
            continue
        if len(kept) == limit:
            return kept, True
        kept.append(item)
    return kept, False


def _members(session: Session, room: str, after: str | None, limit: int) -> tuple[list[Item], bool]:
    rows = session.store.member_rows(room, after, limit + 1)
    found = [({"participant": r["participant"], "state": r["state"]}, r["key"]) for r in rows]
    return found[:limit], len(found) > limit


def _threads(
    session: Session, room: str, after: str | None, limit: int, started: bool
) -> tuple[list[Item], bool]:
    rows = session.store.thread_roots(room, after, limit + 1, started=started)
    found = [({k: v for k, v in r.items() if k != "key"}, r["key"]) for r in rows]
    return found[:limit], len(found) > limit


async def _presence(session: Session, after: str | None, limit: int) -> tuple[list[Item], bool]:
    store = session.store
    follows = delivery.Subscription(store, session.participant, None, session.reach)
    mine: set[str] = follows.following()

    def read(cursor: str | None) -> list[dict[str, Any]]:
        nonlocal mine
        mine = follows.following()  # the rooms it follows now, read again at each chunk
        return store.presence_rows(cursor, CHUNK)

    def take(row: dict[str, Any]) -> Item | None:
        if not follows.sees_presence(row["key"], mine):
            return None
        item: dict[str, Any] = {
            "participant": json.loads(row["key"]),
            "state": row["state"],
            "event": row["event"],
        }
        if row["status"] is not None:
            item["status"] = row["status"]
        return item, row["key"]

    return await _scan(read, take, after, limit)


def _peers(session: Session, after: str | None, limit: int) -> tuple[list[Item], bool]:
    read = session.server.links
    every = read() if read is not None else []
    later = [p for p in every if after is None or p["name"] > after]
    return [(p, p["name"]) for p in later[:limit]], len(later) > limit
