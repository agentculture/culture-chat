"""One node session per signed-in person, and the event streams of that person's pages.

The web program opens a person's node session (``hello.person`` through its own web-marked
account, proof ``private_network``) at sign-in or at the first request that needs it, subscribes
it to live events of every room the person may reach, and keeps it while it is used. Every page
of the person reads that one session through its own :class:`Stream`.

A slow reader never holds anyone back: the session's reader hands each event to every stream
without waiting (``Stream.offer``), and each stream holds at most ``limit`` bytes not yet written
to its page. A stream past its limit is closed at once (its connection is aborted, which drops
what it held), so memory stays bounded and the node session goes on reading. Every other end of a
stream (replaced, sign-out, the node session closed, the browser session's end) aborts its
connection too, and every write of a stream has a deadline (``routes/events.py``), so a reader
that stopped reading never holds a connection. What the browser sees: its event stream ends;
the page's script opens it again after a growing wait (``static/js/stream.js``), and the new
stream starts with a ``ready`` event, after which the page reloads what it shows.
Events between the two streams are not replayed (planned: replay by position).
"""

from __future__ import annotations

import asyncio
import collections
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from culture_chat.aio_client import AsyncSession, NodeError

#: The most streams (pages) one person may hold open; a new one past it ends the oldest.
MAX_STREAMS = 8
#: A node session with no stream and no request for this long is closed.
IDLE_SESSION = 600.0


def sse(event: str, data: Any, event_id: int | None = None) -> bytes:
    """One server-sent event; ``data`` is JSON on one line."""
    head = f"id: {event_id}\n" if event_id is not None else ""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"{head}event: {event}\ndata: {body}\n\n".encode("utf-8")


class Stream:
    """What one page's event stream has not written yet, bounded by ``limit`` bytes."""

    def __init__(self, limit: int, session_hash: str):
        self.limit, self.session_hash = limit, session_hash
        self.items: collections.deque[bytes] = collections.deque()
        #: Beside each item: (position, type, wall_ms) of a chat event, for the log; or None.
        self.marks: collections.deque[tuple | None] = collections.deque()
        self.mark: tuple | None = None  # of the item ``next`` returned last
        self.written = 0  # chat events handed to the writer
        self.size = 0
        self.ended = ""  # why: behind, replaced, node_closed, signed_out, expired
        self.wake = asyncio.Event()
        self.done = asyncio.Event()  # set once, when the stream ends
        self.abort: Callable[[], None] | None = None  # set by the writer: drop the connection

    def offer(self, data: bytes, mark: tuple | None = None) -> None:
        """Queue one event; past the limit the stream ends (never waits, never grows on)."""
        if self.ended:
            return
        if self.items and self.size + len(data) > self.limit:
            self.end("behind")
            return
        self.items.append(data)
        self.marks.append(mark)
        self.size += len(data)
        self.wake.set()

    def end(self, why: str) -> None:
        """End the stream and abort its connection, whatever the reason.

        The connection is aborted even when the stream ends for an ordinary reason (replaced,
        signed out, the node session closed, the browser session's end): a writer blocked on a
        reader that stopped reading would otherwise hold the connection for ever.
        """
        if self.ended:
            return
        self.ended = why
        self.items.clear()
        self.marks.clear()
        self.size = 0
        self.wake.set()
        self.done.set()
        if self.abort is not None:
            self.abort()

    async def next(self, wait: float) -> bytes | None:
        """The next queued event; ``None`` after ``wait`` seconds or when the stream ended."""
        if not self.items and not self.ended:
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), wait)
            except TimeoutError:
                return None
        if self.ended or not self.items:
            return None
        data = self.items.popleft()
        self.mark = self.marks.popleft()
        self.written += self.mark is not None
        self.size -= len(data)
        return data


class Person:
    def __init__(self, email: str, session: AsyncSession):
        self.email, self.session = email, session
        self.streams: list[Stream] = []
        self.used = time.monotonic()

    def on_event(self, frame: dict[str, Any]) -> None:
        data = sse("chat", frame, frame.get("position"))
        event = frame.get("event") or {}
        mark = (frame.get("position"), event.get("type"), (event.get("hlc") or {}).get("wall_ms"))
        for stream in tuple(self.streams):
            stream.offer(data, mark)


class People:
    """The node sessions of the signed-in people, by email."""

    def __init__(self, node_socket: Path, account: str, credential: str, *, timeout: float = 10.0):
        self.node_socket, self.account, self._credential = node_socket, account, credential
        self.timeout = timeout
        self._people: dict[str, Person] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._lock_users: dict[str, int] = {}  # callers holding or waiting for each lock

    def __len__(self) -> int:
        return len(self._people)

    async def session(self, email: str) -> AsyncSession:
        """The person's node session, opened when there is none; raises :class:`NodeError`."""
        person = self._people.get(email)
        if person is not None and not person.session.closed:
            person.used = time.monotonic()
            return person.session
        lock = self._locks.setdefault(email, asyncio.Lock())
        self._lock_users[email] = self._lock_users.get(email, 0) + 1
        try:
            async with lock:
                person = self._people.get(email)
                if person is not None and not person.session.closed:
                    return person.session
                return await self._open(email)
        finally:
            self._lock_users[email] -= 1
            if not self._lock_users[email]:  # no caller holds or waits for it
                del self._lock_users[email]
                del self._locks[email]

    async def _open(self, email: str) -> AsyncSession:
        """Open and subscribe a node session; kept only when both succeed.

        On any other exit (a refusal, or the request cancelled while it waits) the session is
        closed and never kept, so no person is left with a session that receives nothing.
        """
        holder: list[Person] = []
        session = await AsyncSession.open(
            self.node_socket,
            self.account,
            self._credential,
            person=email,
            seconds=self.timeout,
            on_event=lambda frame: holder[0].on_event(frame) if holder else None,
            on_close=self._closed,
        )
        person = Person(email, session)
        holder.append(person)
        subscribed = False
        try:
            await session.subscribe()
            subscribed = True
        finally:
            if not subscribed:
                await session.close()
        if session.closed:  # the node ended it as it answered
            raise NodeError("closed", "the chat node closed the session")
        self._people[email] = person
        return session

    async def reader(self, email: str, on_event) -> AsyncSession:
        """A second, short-lived node session for the person, to read a room's history.

        The caller closes it. Raises :class:`NodeError` as :meth:`session` does.
        """
        return await AsyncSession.open(
            self.node_socket,
            self.account,
            self._credential,
            person=email,
            seconds=self.timeout,
            on_event=on_event,
        )

    def _closed(self, session: AsyncSession) -> None:
        """The node or the web program ended a session: its person's streams end too."""
        for email, person in tuple(self._people.items()):
            if person.session is session:
                del self._people[email]
                for stream in person.streams:
                    stream.end("node_closed")

    def attach(self, email: str, stream: Stream) -> bool:
        """Add a page's stream to the person's open session; false when there is none."""
        person = self._people.get(email)
        if person is None or person.session.closed:
            return False
        person.streams.append(stream)
        while len(person.streams) > MAX_STREAMS:
            person.streams.pop(0).end("replaced")
        return True

    def detach(self, email: str, stream: Stream) -> None:
        person = self._people.get(email)
        if person is not None and stream in person.streams:
            person.streams.remove(stream)
            person.used = time.monotonic()

    def end_streams(self, email: str, session_hash: str) -> int:
        """End the streams opened under one browser session (at sign-out); how many."""
        person = self._people.get(email)
        if person is None:
            return 0
        ended = [s for s in person.streams if s.session_hash == session_hash]
        for stream in ended:
            stream.end("signed_out")
            person.streams.remove(stream)
        return len(ended)

    async def drop(self, email: str) -> None:
        """Close the person's node session (and so every stream of the person)."""
        person = self._people.get(email)
        if person is not None:
            await person.session.close()

    async def drop_if_unused(self, email: str) -> None:
        person = self._people.get(email)
        if person is not None and not person.streams:
            await person.session.close()

    async def reap(self, idle: float = IDLE_SESSION) -> None:
        """Close the sessions with no stream that no request used for ``idle`` seconds."""
        now = time.monotonic()
        for person in tuple(self._people.values()):
            if not person.streams and now - person.used > idle:
                await person.session.close()

    async def close(self) -> None:
        for person in tuple(self._people.values()):
            await person.session.close()
