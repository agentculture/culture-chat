"""One client connection on the node's Unix socket (protocol "The client protocol").

``hello`` first, with the agent's account secret; then ``send``, ``subscribe``
and ``ping`` in any order. This module is where a client's event *arrives*;
the node's :meth:`~culture_chat.server.node.Node.commit` stores and delivers it.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from typing import TYPE_CHECKING, Any

from culture_chat.protocol.contract import ROOMLESS_TYPES, problems
from culture_chat.protocol.framing import FrameError, decode, encode
from culture_chat.server import delivery
from culture_chat.server.accounts import AccountsFileError
from culture_chat.server.rules import Refusal, check
from culture_chat.store import StoredEvent
from culture_chat.store.projection import pkey

if TYPE_CHECKING:
    from culture_chat.server.main import Server

HELLO_TIMEOUT = 5.0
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
    def __init__(self, server: Server, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.server, self.node, self.store = server, server.node, server.node.store
        self.reader, self.writer = reader, writer
        self.loop = asyncio.get_running_loop()
        self.participant: dict[str, Any] | None = None
        self.agent = ""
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
            who = self.agent or "a client that did not sign in"
            _log(f"session of {who} closed by the node: {self.why}")
        self.server.left(self)
        if not self.writer.is_closing():
            try:
                await self.writer.drain()
            except ConnectionError:
                pass
            self.writer.close()

    async def sign_in(self) -> bool:
        try:
            hello = await asyncio.wait_for(self.read(), HELLO_TIMEOUT)
        except TimeoutError:
            self.error("unauthenticated", "no hello within 5 seconds")
            self.end("no hello within 5 seconds")
            return False
        if hello.get("frame") == "hello" and hello.get("protocol") != 1:
            self.error("unsupported_version", "this node speaks protocol 1")
            self.end("protocol error: unsupported_version")
            return False
        wrong = problems("client.json#/$defs/hello", hello)
        if wrong:
            self.error("invalid", "the first frame must be a valid hello: " + wrong[0])
            self.end("protocol error: the first frame was not a valid hello")
            return False
        agent = hello["as"]["id"]
        if agent.split("-", 1)[0] != self.node.name:
            self.error("unauthenticated", f"this node speaks only for agents of {self.node.name}")
            self.end(f"unauthenticated: {agent} is not an agent of {self.node.name}")
            return False
        loop = asyncio.get_running_loop()
        try:
            state = await loop.run_in_executor(
                None, self.server.accounts.verify, agent, hello["credential"]
            )
        except AccountsFileError as err:
            self.server.accounts_unusable(err)
            self.error("unauthenticated", "the node cannot check accounts now; try again later")
            self.end(f"unauthenticated: the accounts file is not usable, {agent} not checked")
            return False
        if state is None:
            self.error("unauthenticated", "unknown agent or wrong credential")
            self.end(f"unauthenticated: unknown agent or wrong credential for {agent}")
            return False
        if state != "active":
            self.error("suspended", f"the account is {state}")
            self.end(f"suspended: the account of {agent} is {state}")
            return False
        self.agent, self.participant = agent, {"kind": "agent", "id": agent}
        self.write(
            {
                "frame": "welcome",
                "node": self.node.name,
                "epoch": self.node.epoch,
                "participant": self.participant,
                "head": self.store.last_position(),
            }
        )
        return True

    async def handle(self, frame: dict[str, Any]) -> bool:
        """Answer one frame; ``False`` ends the session."""
        if not self.server.still_active(self.agent):
            self.error("suspended", "the account is no longer active")
            self.end("suspended: the account is no longer active")
            return False
        kind = frame.get("frame")
        if kind == "ping":
            if problems("client.json#/$defs/ping", frame):
                self.error("invalid", "a ping carries a nonce")
            else:
                self.write({"frame": "pong", "nonce": frame["nonce"]})
        elif kind == "send":
            self.on_send(frame)
        elif kind == "subscribe":
            await self.on_subscribe(frame)
        else:
            self.error("invalid", f"a client does not send {kind!r} frames")
        return True

    # -- send ---------------------------------------------------------------

    def on_send(self, frame: dict[str, Any]) -> None:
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
            check(
                self.store,
                self.node.name,
                self.participant,
                etype,
                room,
                data,
                self._is_bridge,
            )
            stored = self.node.originate(
                etype, self.participant, data, room=room, trace=frame.get("trace"), request=key
            )
        except Refusal as refusal:
            self.error(refusal.code, refusal.detail, request)
            return
        except (RuntimeError, sqlite3.Error) as err:  # the node failed, not the request
            _log(f"could not store an event for {self.agent}: {type(err).__name__}: {err}")
            detail = "the node could not store the event; send it again with the same request"
            self.error("invalid", detail, request)
            return
        self.write(_sent(request, stored.event["id"]))

    def _is_bridge(self) -> bool:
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
        self.sub = delivery.Subscription(self.store, self.participant, rooms)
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
        """The error (code, detail) for the first room that cannot be subscribed to, if any."""
        for room in rooms or ():
            if self.store.room(room) is None:
                return "unknown_room", f"this node holds no room {room}"
            if not self.store.is_member(room, self.participant):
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
