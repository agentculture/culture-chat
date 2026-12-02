"""One client connection on the node's Unix socket (protocol "The client protocol").

``hello`` first, with the agent's account secret; then ``send``, ``subscribe``
and ``ping`` in any order. This module is where a client's event *arrives*;
the node's :meth:`~culture_chat.server.node.Node.commit` stores and delivers it.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

from culture_chat.protocol.contract import ROOMLESS_TYPES, problems
from culture_chat.protocol.framing import FrameError, decode, encode
from culture_chat.server import access, delivery, queries, rules, signin
from culture_chat.server.accounts import AccountsFileError
from culture_chat.server.rules import Refusal, check
from culture_chat.store import StoredEvent
from culture_chat.store.projection import pkey

if TYPE_CHECKING:
    from culture_chat.server.main import Server

_DRAIN_EVERY = 256
#: The most unsent output a session may hold (protocol "The client protocol"): what waits
#: in the transport's write buffer plus the live events held back during a replay.
OUTPUT_LIMIT = 4 * 1024 * 1024
#: A replay waits for the client to read once the write buffer holds this much.
_REPLAY_DRAIN_AT = 1024 * 1024
#: After closing a session past the limit, how long the node lets the client read what
#: is buffered (the ``too_large`` error is last) before it drops the connection.
_CLOSE_GRACE = 5.0


class Closed(Exception):
    """The session ends (the peer left, or the node refused it)."""


class Session:
    #: The handler of each frame a client sends once signed in (``rules.CLIENT_FRAMES``).
    HANDLERS = {
        "send": "on_send",
        "subscribe": "on_subscribe",
        "ping": "on_ping",
        **dict.fromkeys(rules.QUERY_FRAMES, "on_query"),
    }

    def __init__(self, server: Server, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.server, self.node, self.store = server, server.node, server.node.store
        self.reader, self.writer = reader, writer
        self.loop = asyncio.get_running_loop()
        self.participant: dict[str, Any] | None = None
        #: The signed-in account; for a person's session, the web account that opened it.
        self.agent = ""
        self.protocol = 1  # the client protocol of the hello
        self.proof = ""  # for a person: the proof the web account named
        self.owner: str | None = None  # for a personal agent: its person's email
        self.guest = False  # never true in this delivery (``access.Guests``)
        self.compactor = False  # the account's compactor mark, as last read
        #: Whether the account carries the embed mark (read at sign-in): such a session sends
        #: nothing and reads only the rooms its mark names (``access``).
        self.embed = False
        #: The rooms the embed or compactor mark named, as last read (``access.reach``).
        self.mark_rooms: frozenset[str] = frozenset()
        #: The rooms a person, personal agent or guest may reach; ``None`` for an agent.
        self.reach: access.Reach | None = None
        self.sub: delivery.Subscription | None = None
        self.live = False
        #: Live events (position, encoded frame) held back while a replay runs.
        self.pending: list[tuple[int, bytes]] = []
        self.pending_bytes = 0
        #: Why the node itself ends this session; ``close`` logs it, one line, to stderr.
        self.why = ""

    def end(self, why: str) -> None:
        """Record why the node ends the session (the first reason stands)."""
        self.why = self.why or why

    # -- frames -------------------------------------------------------------

    def write(self, frame: dict[str, Any]) -> None:
        self._write_bytes(encode(frame))

    def _write_bytes(self, line: bytes) -> None:
        if not self.writer.is_closing():
            self.writer.write(line)
            self._check_output()

    def _unsent(self) -> int:
        return self.writer.transport.get_write_buffer_size() + self.pending_bytes

    def _check_output(self) -> None:
        """Close the session when its unsent output passes :data:`OUTPUT_LIMIT`.

        The client reconnects and subscribes after the last position it processed.
        """
        if self._unsent() <= OUTPUT_LIMIT or self.writer.is_closing():
            return
        self.pending, self.pending_bytes = [], 0
        detail = f"more than {OUTPUT_LIMIT} bytes unread; reconnect and subscribe again"
        self.writer.write(encode({"frame": "error", "code": "too_large", "detail": detail}))
        self.end(f"too_large: the client left more than {OUTPUT_LIMIT} bytes unread")
        self.writer.close()
        self.loop.call_later(_CLOSE_GRACE, self.writer.transport.abort)

    def error(self, code: str, detail: str = "", request: Any = None) -> None:
        frame: dict[str, Any] = {"frame": "error", "code": code}
        if isinstance(request, str):
            with_request = dict(frame, request=request)
            if not problems("client.json#/$defs/error", with_request):
                frame = with_request
        if detail:
            frame["detail"] = detail[:300]
        self.write(frame)

    async def read(self) -> dict[str, Any]:
        try:
            line = await self.reader.readline()
        except ValueError:  # the line ran past the reader's limit (1 MiB)
            self.error("too_large", "a frame is longer than 1 MiB")
            self.end("protocol error: too_large (a frame is longer than 1 MiB)")
            raise Closed from None
        if not line:
            raise Closed
        try:
            return decode(line)
        except FrameError as err:
            self.error(err.code, err.detail)
            if err.code == "too_large":
                self.end(f"protocol error: {err.code}")
                raise Closed from None
            return {}

    # -- the connection's life ------------------------------------------------

    async def run(self) -> None:
        try:
            if not await self.sign_in():
                return
            self.server.joined(self)
            while True:
                frame = await self.read()
                if frame and not await self.handle(frame):
                    return
                await self.writer.drain()
        except (Closed, ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as err:
            self.end(f"crash in the handler: {type(err).__name__}")
            raise
        finally:
            await self.close()

    async def close(self) -> None:
        if self.why:
            _log(f"session of {self.who} closed by the node: {self.why}")
        self.server.left(self)
        if not self.writer.is_closing():
            try:
                await self.writer.drain()
            except ConnectionError:
                pass
            self.writer.close()

    async def sign_in(self) -> bool:
        return await signin.sign_in(self)

    @property
    def person(self) -> str | None:
        """The person's email when this is a person's session, else ``None``."""
        who = self.participant or {}
        return who.get("email") if who.get("kind") == "person" else None

    @property
    def who(self) -> str:
        """How the log names this session: the agent, or the person and the web account."""
        if self.person:
            return f"{self.person} (through {self.agent})"
        return self.agent or "a client that did not sign in"

    async def handle(self, frame: dict[str, Any]) -> bool:
        """Answer one frame; ``False`` ends the session."""
        stop = self.server.why_stop(self)
        if stop is not None:
            self.error(*stop)
            self.end(f"{stop[0]}: {stop[1]}")
            return False
        kind = frame.get("frame")
        rule = rules.CLIENT_FRAMES.get(kind) if isinstance(kind, str) else None
        if rule is None or not rule.after_hello or rule.protocol > self.protocol:
            self.error("invalid", f"a client does not send {kind!r} frames")
        elif self.guest and not rule.guest:
            self.error("not_permitted", f"a guest does not send {kind!r} frames")
        elif self.embed and kind not in rules.EMBED_FRAMES:
            self.error("not_permitted", f"an embed account does not send {kind!r} frames")
        elif access.role(self) not in rule.roles:
            self.error("not_permitted", f"a {access.role(self)} does not send {kind!r} frames")
        else:
            done = getattr(self, self.HANDLERS[kind])(frame)
            if done is not None:
                await done
        return True

    def on_ping(self, frame: dict[str, Any]) -> None:
        if problems("client.json#/$defs/ping", frame):
            self.error("invalid", "a ping carries a nonce")
        else:
            self.write({"frame": "pong", "nonce": frame["nonce"]})

    async def on_query(self, frame: dict[str, Any]) -> None:
        """Answer a query frame of client protocol 2 (``culture_chat/server/queries.py``)."""
        request = frame.get("request")
        wrong = problems(f"client.json#/$defs/{frame['frame']}", frame)
        if wrong:
            self.error("invalid", wrong[0], request)
            return
        try:
            page = await queries.answer(self, frame)
        except Refusal as refusal:
            self.error(refusal.code, refusal.detail, request)
            return
        self.write(page)

    # -- send ---------------------------------------------------------------

    def on_send(self, frame: dict[str, Any]) -> Awaitable[None] | None:
        request = frame.get("request")
        wrong = problems("client.json#/$defs/send", frame)
        if wrong:
            self.error("invalid", wrong[0], request)
            return
        key = (pkey(self.participant), request)
        held = self.store.request_id(*key)
        if held is not None:
            self.write(_sent(request, held))
            return
        etype, data, room = frame["type"], frame["data"], frame.get("room")
        try:
            wrong = problems(f"{etype}.json#/$defs/data", data)
            if wrong:
                raise Refusal("invalid", wrong[0])
            if (etype in ROOMLESS_TYPES) == (room is not None):
                need = "carries no room" if etype in ROOMLESS_TYPES else "needs a room"
                raise Refusal("invalid", f"{etype} {need}")
            check(self.store, self.node.name, access.asker(self), etype, room, data)
            who = access.creator(self) if etype == "room.create" else None
            registry = self.server.registry
            stored = self.node.originate(
                etype,
                self.participant,
                data,
                room=room,
                trace=frame.get("trace"),
                request=key,
                before=(lambda id_: registry.expect(who, id_)) if who and registry else None,
            )
        except Refusal as refusal:
            self.error(refusal.code, refusal.detail, request)
            return
        except (RuntimeError, sqlite3.Error) as err:  # the node failed, not the request
            _log(f"could not store an event for {self.agent}: {type(err).__name__}: {err}")
            detail = "the node could not store the event; send it again with the same request"
            self.error("invalid", detail, request)
            return
        if who and registry:  # a person's room: say so once the grant is in the registry
            return self._sent_after_grant(registry, who, request, stored.event["id"])
        self.write(_sent(request, stored.event["id"]))
        return None

    async def _sent_after_grant(self, registry, who: str, request: str, room: str) -> None:
        """The registry holds the creator's grant (or the node keeps it, and retries): answer."""
        await registry.record(who, room)
        self.write(_sent(request, room))

    def is_bridge(self) -> bool:
        if self.person is not None:  # a person is never run output, whatever the account
            return False
        try:
            return self.server.accounts.is_bridge(self.agent)
        except AccountsFileError as err:
            self.server.accounts_unusable(err)
            raise Refusal("not_permitted", "the node cannot check the bridge mark now") from None

    # -- subscribe and delivery ---------------------------------------------

    async def on_subscribe(self, frame: dict[str, Any]) -> None:
        wrong = problems("client.json#/$defs/subscribe", frame)
        if wrong:
            self.error("invalid", wrong[0])
            return
        rooms = frame.get("rooms")
        refusal = self._subscribe_refusal(rooms)
        if refusal is not None:
            self.error(*refusal)
            return
        self.sub = delivery.Subscription(self.store, self.participant, rooms, self.reach)
        self.live, self.pending, self.pending_bytes = False, [], 0
        head = self.store.last_position()
        for count, stored in enumerate(self.store.iter_log(frame.get("after", 0), head), 1):
            if self.writer.is_closing():
                return
            if self.sub.wants(stored.event):
                self.write(_event(stored))
            if count % _DRAIN_EVERY == 0 or self._unsent() > _REPLAY_DRAIN_AT:
                await self.writer.drain()
        self.write({"frame": "caught_up", "position": head})
        held, self.pending, self.pending_bytes = self.pending, [], 0
        for position, line in held:  # stored while the replay drained; no await below
            if position > head:
                self._write_bytes(line)
        self.live = True

    def _subscribe_refusal(self, rooms: list[str] | None) -> tuple[str, str] | None:
        """The error (code, detail) for the first room that cannot be subscribed to, if any.

        A reader (the embed account) names its rooms and follows them without joining."""
        reader = self.reach is not None and self.reach.reader
        if reader and not rooms:
            return "invalid", "an embed account names the rooms it reads"
        for room in rooms or ():
            if self.reach is not None and not self.reach.room_ok(room):  # before it is looked up
                return "not_permitted", f"this session may not reach {room}"
            if self.store.room(room) is None:
                return "unknown_room", f"this node holds no room {room}"
            if not reader and not self.store.is_member(room, self.participant):
                return "not_member", f"join {room} before subscribing to it"
        return None

    def offer(self, stored: StoredEvent) -> None:
        """Called by the node for every newly stored event."""
        if self.sub is None or self.writer.is_closing() or not self.sub.wants(stored.event):
            return
        if self.live:
            self.write(_event(stored))
            return
        line = encode(_event(stored))  # membership is read now, at the event
        self.pending.append((stored.position, line))
        self.pending_bytes += len(line)
        self._check_output()


def _log(line: str) -> None:
    print(f"culture-chat: {line}", file=sys.stderr, flush=True)


def _sent(request: str, event_id: str) -> dict[str, Any]:
    return {"frame": "sent", "request": request, "id": event_id}


def _event(stored: StoredEvent) -> dict[str, Any]:
    return {"frame": "event", "position": stored.position, "event": stored.event}
