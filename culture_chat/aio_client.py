"""A client of the node's Unix socket that does not block: asyncio, client protocol 2.

The web program holds one :class:`AsyncSession` per signed-in person, opened as ``hello.person``
through its own account (which carries the ``web`` mark) and naming the proof it checked
(``docs/protocol/client-v2.md``); and may hold one for itself, as an agent at protocol 2, for
what only an agent session with no owner may ask (``peers``).

One task per session reads the node's frames as they come: an answer goes to the request that
waits for it, an event to ``on_event``. ``on_event`` runs on the loop and must not block or
await; a consumer that cannot keep up drops or closes on its own side, so the session never
stops reading and the node never sees a slow reader here. The blocking client
(``culture_chat/client.py``) stays as it is for agents and the bridge. Standard library only,
and nothing of the node: this module imports neither ``client.py`` (which loads the store's
ids) nor the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from culture_chat import __version__
from culture_chat.protocol.framing import MAX_LINE, FrameError, decode, encode

Frame = dict[str, Any]
PROTOCOL = 2
PROOFS = ("private_network", "password_code")
#: ``subscribe`` after this position replays nothing: the session gets live events only.
LIVE = 9007199254740991
#: The most pages one query reads (200 items a page).
MAX_PAGES = 1000
QUERIES = ("rooms", "members", "threads", "presence", "peers")


class NodeError(Exception):
    """The node refused, or the session ended. ``code`` is a ``client.json`` error code, or
    ``closed`` (the connection ended) or ``timeout`` (no answer in time)."""

    def __init__(self, code: str, detail: str = "", request: str | None = None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail, self.request = code, detail, request


def _hello(account: str, credential: str, person: str | None, proof: str) -> Frame:
    hello: Frame = {
        "frame": "hello",
        "protocol": PROTOCOL,
        "as": {"kind": "agent", "id": account},
        "credential": credential,
        "software": f"culture-chat-web {__version__}"[:64],
    }
    if person is not None:
        hello["person"] = {"email": person.lower(), "proof": proof}
    return hello


class AsyncSession:
    """One connection to the node; see :meth:`open`."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        welcome: Frame,
        timeout: float,
        on_event: Callable[[Frame], Any] | None,
        on_close: Callable[[AsyncSession], Any] | None,
    ):
        self._reader, self._writer, self.welcome = reader, writer, welcome
        self.timeout = timeout
        self._on_event, self._on_close = on_event, on_close
        self._waiting: dict[str, asyncio.Future[Frame]] = {}
        self._subscribing: asyncio.Future[Frame] | None = None
        self._write_lock = asyncio.Lock()
        self.closed = False
        #: Why the session ended: the node's pushed error (``code: detail``) or ``closed``.
        self.why = ""
        self._task = asyncio.create_task(self._run())

    @property
    def participant(self) -> Frame:
        return self.welcome.get("participant", {})

    @property
    def protocol(self) -> int:
        return self.welcome.get("protocol", 1)

    @classmethod
    async def open(
        cls,
        socket_path: str | Path,
        account: str,
        credential: str,
        *,
        person: str | None = None,
        proof: str = "private_network",
        timeout: float = 10.0,
        on_event: Callable[[Frame], Any] | None = None,
        on_close: Callable[[AsyncSession], Any] | None = None,
    ) -> AsyncSession:
        """Sign in as ``account``; with ``person`` (an email, lower-cased here), for that person.

        Raises :class:`NodeError` with the node's code when it refuses, ``closed`` when no node
        answers, ``timeout`` when the welcome does not come within ``timeout`` seconds.
        """
        if proof not in PROOFS:
            raise ValueError(f"a proof is one of {', '.join(PROOFS)}")
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(socket_path), limit=MAX_LINE + 1), timeout
            )
        except (OSError, TimeoutError) as err:
            raise NodeError("closed", f"no node answers on its socket: {err}") from None
        try:
            writer.write(encode(_hello(account, credential, person, proof)))
            await asyncio.wait_for(writer.drain(), timeout)
            line = await asyncio.wait_for(reader.readline(), timeout)
            if not line:
                raise NodeError("closed", "the node closed the connection")
            welcome = decode(line)
        except TimeoutError:
            writer.close()
            raise NodeError("timeout", "no welcome from the node in time") from None
        except (OSError, ValueError) as err:  # FrameError is a ValueError
            writer.close()
            raise NodeError("closed", f"the hello failed: {type(err).__name__}") from None
        except BaseException:
            writer.close()
            raise
        if welcome.get("frame") != "welcome":
            writer.close()
            raise NodeError(welcome.get("code", "invalid"), welcome.get("detail", ""))
        return cls(reader, writer, welcome, timeout, on_event, on_close)

    # -- reading ------------------------------------------------------------------------

    async def _run(self) -> None:
        try:
            while True:
                try:
                    line = await self._reader.readline()
                except (ValueError, OSError) as err:  # longer than the limit, or broken
                    self.why = self.why or f"closed: {type(err).__name__}"
                    return
                if not line:
                    return
                try:
                    frame = decode(line)
                except FrameError:
                    continue
                self._dispatch(frame)
        finally:
            self._finish()

    def _dispatch(self, frame: Frame) -> None:
        kind, request = frame.get("frame"), frame.get("request")
        if kind == "event":
            if self._on_event is not None:
                self._on_event(frame)
            return
        if isinstance(request, str) and request in self._waiting:
            future = self._waiting.pop(request)
            if not future.done():
                future.set_result(frame)
            return
        if kind == "caught_up" or (kind == "error" and self._subscribing is not None):
            future, self._subscribing = self._subscribing, None
            if future is not None and not future.done():
                future.set_result(frame)
            return
        if kind == "error":  # pushed by the node; it closes the session after it
            self.why = f"{frame.get('code', 'invalid')}: {frame.get('detail', '')}"

    def _finish(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.why = self.why or "closed"
        code, _, detail = self.why.partition(": ")
        pending = list(self._waiting.values())
        if self._subscribing is not None:
            pending.append(self._subscribing)
        self._waiting.clear()
        self._subscribing = None
        for future in pending:
            if not future.done():
                future.set_exception(NodeError(code, detail))
        self._writer.close()
        if self._on_close is not None:
            self._on_close(self)

    # -- requests -----------------------------------------------------------------------

    async def _write(self, frame: Frame) -> None:
        if self.closed:
            code, _, detail = self.why.partition(": ")
            raise NodeError(code or "closed", detail)
        async with self._write_lock:
            try:
                self._writer.write(encode(frame))
                await asyncio.wait_for(self._writer.drain(), self.timeout)
            except (OSError, TimeoutError) as err:
                raise NodeError("closed", f"the connection broke: {type(err).__name__}") from None

    async def _await(self, future: asyncio.Future[Frame], frame: Frame) -> Frame:
        await self._write(frame)
        try:
            answer = await asyncio.wait_for(future, self.timeout)
        except TimeoutError:
            raise NodeError("timeout", "no answer from the node in time") from None
        if answer.get("frame") == "error":
            raise NodeError(
                answer.get("code", "invalid"), answer.get("detail", ""), answer.get("request")
            )
        return answer

    async def _ask(self, frame: Frame) -> Frame:
        request = frame["request"]
        future: asyncio.Future[Frame] = asyncio.get_running_loop().create_future()
        self._waiting[request] = future
        try:
            return await self._await(future, frame)
        finally:
            self._waiting.pop(request, None)

    async def send(
        self, etype: str, data: Frame, *, room: str | None = None, request: str | None = None
    ) -> str:
        """Ask the node to create one event; its id. A repeated ``request`` is one event."""
        frame: Frame = {
            "frame": "send",
            "request": request or secrets.token_hex(16),
            "type": etype,
            "data": data,
        }
        if room is not None:
            frame["room"] = room
        return (await self._ask(frame))["id"]

    async def post(
        self, room: str, text: str, *, thread: str | None = None, reply_to: str | None = None
    ) -> str:
        data: Frame = {"text": text}
        if thread:
            data["thread"] = thread
        if reply_to:
            data["reply_to"] = reply_to
        return await self.send("message.post", data, room=room)

    async def join(self, room: str) -> str:
        return await self.send("member.join", {}, room=room)

    async def subscribe(self, rooms: list[str] | None = None, after: int = LIVE) -> int:
        """Ask for events (default: every room the session may reach and has joined) after
        ``after`` (default: live only); the position the node caught up to."""
        if self._subscribing is not None:
            raise NodeError("invalid", "a subscribe is already waiting for its answer")
        frame: Frame = {"frame": "subscribe", "after": after}
        if rooms:
            frame["rooms"] = list(rooms)
        future: asyncio.Future[Frame] = asyncio.get_running_loop().create_future()
        self._subscribing = future
        try:
            return (await self._await(future, frame))["position"]
        finally:
            if self._subscribing is future:
                self._subscribing = None

    async def query(self, kind: str, *, limit: int | None = None, **fields: Any) -> list[Frame]:
        """Every item of one query frame (``rooms``, ``members``, ...), all pages read."""
        if kind not in QUERIES:
            raise ValueError(f"not a query: {kind!r}")
        found: list[Frame] = []
        after: str | None = None
        for _ in range(MAX_PAGES):
            frame: Frame = {"frame": kind, "request": secrets.token_hex(8), **fields}
            if limit is not None:
                frame["limit"] = limit
            if after is not None:
                frame["after"] = after
            page = await self._ask(frame)
            found.extend(page.get(kind, []))
            after = page.get("next")
            if after is None:
                return found
        raise NodeError("too_large", f"more than {MAX_PAGES} pages of {kind}")

    async def rooms(self) -> list[Frame]:
        return await self.query("rooms")

    async def peers(self) -> list[Frame]:
        """The node's links (an agent session with no owner only)."""
        return await self.query("peers")

    async def close(self) -> None:
        """End the session; the reader task finishes and ``on_close`` is called once."""
        self._writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(self._task), self.timeout)
        self._finish()
