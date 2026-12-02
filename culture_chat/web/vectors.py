"""The vectors of a room's messages, for the drawing: only for messages the node gave the person.

The web program reaches Postgres as its own role (migration 0005), which may read vectors but not
people or grants, so it cannot itself tell whether a person may see a room. It asks the node: a
second, short-lived node session of the person (``People.reader``) replays the room after
position 0 until the node says ``caught_up``, exactly as a page's history is read
(``history.py``); the node applies the person's grants and membership to that replay. The ids of
the ``message.post`` events it returned are the only ids whose vectors are read
(``message_id = ANY(...)``), so neither a room without a grant nor a vector filed under a room for
a message the node did not return is ever given.

What leaves here is ids and numbers: the vectors as little-endian float32, base64, row after
row, in the order they were written; never a message's text. ``since`` (a cursor the previous
answer gave, microseconds) asks for the vectors written from then on, inclusive, so a page can
append what the embed program wrote since; the page drops ids it already holds. At most
:data:`MAX_ROWS` rows go in one answer (``more`` says when there are others).
"""

from __future__ import annotations

import asyncio
import base64
import collections
import re
import struct
from typing import Any

MODEL = "gemma2-embed"
DIMENSION = 256
MAX_ROWS = 4000
#: The most message ids of one room read from the node for one answer (the latest kept).
MAX_IDS = 100_000
ROOM_ID = re.compile(r"[a-z0-9]{1,32}\.[0-7][0-9A-HJKMNP-TV-Z]{25}\.[1-9][0-9]{0,15}", re.ASCII)
CURSOR = re.compile(r"[0-9]{1,19}", re.ASCII)
POST = "message.post"

_READ = (
    "SELECT message_id, embedding::real[], "
    "(extract(epoch FROM created_at) * 1000000)::bigint FROM vectors "
    "WHERE room = %s AND model = %s AND message_id = ANY(%s) "
    "AND created_at >= timestamptz 'epoch' + %s * interval '1 microsecond' "
    "ORDER BY created_at, message_id LIMIT %s"
)


async def visible_messages(people: Any, email: str, room: str) -> list[str]:
    """The ids of the room's messages the node sends the person, in log order.

    Raises ``NodeError`` as the node refuses: ``not_permitted`` for a room without a grant,
    ``not_member`` for a room not joined, ``unknown_room``."""
    ids: collections.deque[str] = collections.deque(maxlen=MAX_IDS)

    def on_event(frame: dict[str, Any]) -> None:
        event = frame.get("event") or {}
        if event.get("room") == room and event.get("type") == POST:
            ids.append(event["id"])

    session = await people.reader(email, on_event)
    try:
        await session.subscribe([room], after=0)
    finally:
        await session.close()
    return list(ids)


class VectorReader:
    """The ``vectors`` table through the web program's pool, from a worker thread."""

    def __init__(self, pool: Any):
        self._pool = pool

    def _read(self, room: str, ids: list[str], since: int) -> list[tuple]:
        with self._pool.connection() as conn:
            return conn.execute(_READ, (room, MODEL, ids, since, MAX_ROWS + 1)).fetchall()

    async def answer(self, room: str, ids: list[str], since: int) -> dict[str, Any]:
        rows = await asyncio.to_thread(self._read, room, ids, since) if ids else []
        more = len(rows) > MAX_ROWS
        rows = [r for r in rows[:MAX_ROWS] if r[1] is not None and len(r[1]) == DIMENSION]
        packed = b"".join(struct.pack(f"<{DIMENSION}f", *row[1]) for row in rows)
        return {
            "room": room,
            "model": MODEL,
            "dimension": DIMENSION,
            "count": len(rows),
            "messages": len(ids),
            "ids": [row[0] for row in rows],
            "vectors": base64.b64encode(packed).decode("ascii"),
            "cursor": str(rows[-1][2] if rows else since),
            "more": more,
        }
