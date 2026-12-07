"""The vectors of a room's messages, for the drawing: only for messages the node gave the person.

The web program reaches Postgres as its own role (migration 0005), which may read vectors but not
people or grants, so it cannot itself tell whether a person may see a room. It asks the node: a
second, short-lived node session of the person (``People.reader``) replays the room until the
node says ``caught_up``, exactly as a page's history is read (``history.py``); the node applies
the person's grants and membership to that replay. The ids of the ``message.post`` events it
returned are the only ids whose vectors are read (``message_id = ANY(...)``), so neither a room
without a grant nor a vector filed under a room for a message the node did not return is ever
given.

The ids a person's replay returned, and the position it reached, are kept per browser session
and room (:class:`Seen`, at most :data:`MAX_SEEN` of them, each forgotten :data:`SEEN_FOR_S`
seconds after its last use), so a later call (the page's poll, the next part of an answer) asks
the node only for what came after that position; the node still checks the person's access on
every call, and a refusal forgets what was kept. At most :data:`MAX_IDS` ids are kept per room
(the latest); an answer says how many older messages are not drawn (``not_drawn``) rather than
dropping them silently.

What leaves here is ids and numbers: the vectors as little-endian float32, base64, row after
row, ordered by (time written, message id); never a message's text. ``since`` is the cursor the
previous answer gave (``<microseconds>~<message id>``, or microseconds alone): the vectors written
after that row, so every answer that has rows moves the cursor on. At most :data:`MAX_ROWS` rows
go in one answer (``more`` says when there are others).

Only the vectors of one model are read: the model named in the embed program's
``<state>/embed.json`` (``embed.config.model_of``; ``gemma2-embed`` when the file is missing, the
model read last while it cannot be used), read again for each answer. Vectors of two models are
two different spaces
and are never drawn together: after a change of model, the vectors written under the old name are
not drawn (and not embedded again; ``docs/embed.md``).
"""

from __future__ import annotations

import asyncio
import base64
import collections
import re
import struct
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from culture_chat.embed.config import MODEL, model_of
from culture_chat.web.limits import SignInLimit

DIMENSION = 256
MAX_ROWS = 4000
#: The most message ids of one room kept for one person's drawing (the latest kept).
MAX_IDS = 100_000
#: The most (browser session, room) pairs whose replay is kept, and for how long after use.
MAX_SEEN = 1000
SEEN_FOR_S = 600.0
#: How many ``/api/vectors`` calls one person may make in :data:`CALLS_WINDOW_S` seconds.
CALLS = 60
CALLS_WINDOW_S = 60.0
#: The latest cursor time taken, in microseconds since the epoch (the year 2286).
MAX_SINCE = 9_999_999_999_999_999
ROOM_ID = re.compile(r"[a-z0-9]{1,32}\.[0-7][0-9A-HJKMNP-TV-Z]{25}\.[1-9]\d{0,15}", re.ASCII)
CURSOR = re.compile(r"(\d{1,16})(?:~([A-Za-z0-9.\-]{1,200}))?", re.ASCII)
POST = "message.post"

_READ = (
    "SELECT message_id, embedding::real[], "
    "(extract(epoch FROM created_at) * 1000000)::bigint FROM vectors "
    "WHERE room = %s AND model = %s AND message_id = ANY(%s) "
    "AND (created_at, message_id) > "
    "(timestamptz 'epoch' + %s * interval '1 microsecond', %s) "
    "ORDER BY created_at, message_id LIMIT %s"
)


def parse_cursor(text: str) -> tuple[int, str] | None:
    """``(microseconds, message id)`` of a cursor; ``None`` when malformed or out of range."""
    found = CURSOR.fullmatch(text)
    if found is None or int(found.group(1)) > MAX_SINCE:
        return None
    return int(found.group(1)), found.group(2) or ""


@dataclass
class Seen:
    """What one browser session's replays of one room returned so far."""

    ids: collections.deque[str] = field(default_factory=collections.deque)
    held: set[str] = field(default_factory=set)
    position: int = 0
    not_drawn: int = 0
    used: float = 0.0

    def add(self, message_id: str) -> None:
        if message_id in self.held:
            return
        self.ids.append(message_id)
        self.held.add(message_id)
        if len(self.ids) > MAX_IDS:
            self.held.discard(self.ids.popleft())
            self.not_drawn += 1


class VectorState:
    """The web program's memory for the drawing: the kept replays and each person's calls."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.seen: dict[tuple[str, str], Seen] = {}
        self.calls = SignInLimit(CALLS, CALLS_WINDOW_S, clock)

    def take(self, key: tuple[str, str]) -> Seen:
        now = self.clock()
        for old, seen in tuple(self.seen.items()):
            if now - seen.used >= SEEN_FOR_S:
                del self.seen[old]
        seen = self.seen.pop(key, None) or Seen()
        while len(self.seen) >= MAX_SEEN:
            del self.seen[next(iter(self.seen))]  # the least recently used
        seen.used = now
        self.seen[key] = seen
        return seen

    def forget(self, key: tuple[str, str]) -> None:
        self.seen.pop(key, None)


_STATES: weakref.WeakKeyDictionary[Any, VectorState] = weakref.WeakKeyDictionary()


def state_of(app: Any) -> VectorState:
    """The drawing's memory of one web program (one per ``App``)."""
    found = _STATES.get(app)
    if found is None:
        found = _STATES[app] = VectorState()
    return found


async def visible_messages(people: Any, email: str, room: str, seen: Seen) -> None:
    """Add to ``seen`` the ids of the room's messages the node sends the person after
    ``seen.position``, in log order, and move the position on.

    Raises ``NodeError`` as the node refuses: ``not_permitted`` for a room without a grant,
    ``not_member`` for a room not joined, ``unknown_room``."""
    after = seen.position
    found: list[tuple[int, str]] = []

    def on_event(frame: dict[str, Any]) -> None:
        event = frame.get("event") or {}
        position = frame.get("position")
        if event.get("room") == room and event.get("type") == POST:
            if isinstance(position, int) and position > after:
                found.append((position, event["id"]))

    session = await people.reader(email, on_event)
    try:
        head = await session.subscribe([room], after=after)
    finally:
        await session.close()
    for _position, message_id in sorted(found):
        seen.add(message_id)
    seen.position = max(after, head if isinstance(head, int) else after)


#: The model each ``embed.json`` named when it was last usable (``model_of``'s ``held``).
_HELD: dict[Path, str] = {}


async def configured_model(embed_config: Path | None) -> str:
    """The model whose vectors are drawn: the one ``embed_config`` names, read off the loop;
    :data:`MODEL` without a file, and the model read last while the file cannot be used."""
    if embed_config is None:
        return MODEL
    held = _HELD.get(embed_config, MODEL)
    model = await asyncio.to_thread(model_of, embed_config, held)
    _HELD[embed_config] = model
    return model


class VectorReader:
    """The ``vectors`` table through the web program's pool, from a worker thread; only the
    vectors written under ``model``."""

    def __init__(self, pool: Any, model: str = MODEL):
        self._pool, self.model = pool, model

    def _read(self, room: str, ids: list[str], since: tuple[int, str]) -> list[tuple]:
        with self._pool.connection() as conn:
            params = (room, self.model, ids, since[0], since[1], MAX_ROWS + 1)
            return conn.execute(_READ, params).fetchall()

    async def answer(self, room: str, seen: Seen, since: tuple[int, str]) -> dict[str, Any]:
        ids = list(seen.ids)
        rows = await asyncio.to_thread(self._read, room, ids, since) if ids else []
        more = len(rows) > MAX_ROWS
        rows = rows[:MAX_ROWS]
        cursor = f"{rows[-1][2]}~{rows[-1][0]}" if rows else _text(since)
        rows = [r for r in rows if r[1] is not None and len(r[1]) == DIMENSION]
        packed = b"".join(struct.pack(f"<{DIMENSION}f", *row[1]) for row in rows)
        return {
            "room": room,
            "model": self.model,
            "dimension": DIMENSION,
            "count": len(rows),
            "messages": len(ids),
            "not_drawn": seen.not_drawn,
            "ids": [row[0] for row in rows],
            "vectors": base64.b64encode(packed).decode("ascii"),
            "cursor": cursor,
            "more": more,
        }


def _text(since: tuple[int, str]) -> str:
    return f"{since[0]}~{since[1]}" if since[1] else str(since[0])
