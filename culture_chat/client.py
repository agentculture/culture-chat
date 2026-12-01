"""The Python client of a local node, for agents, the CLI and (later) the run bridge.

Standard library only: the node signs, so a client needs no key and no
dependency (protocol "The client protocol"). One :class:`Client` is one
connection over the node's Unix socket. Requests block until the node answers;
events that arrive meanwhile wait in the client's inbox until read with
:meth:`Client.next_event`, :meth:`Client.wait_for` or :meth:`Client.drain`.
"""

from __future__ import annotations

import collections
import errno
import math
import secrets
import socket
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from culture_chat import __version__
from culture_chat.paths import socket_path as default_socket_path
from culture_chat.protocol.framing import MAX_LINE, decode, encode
from culture_chat.store.ids import order_key

Frame = dict[str, Any]

NODE_WAIT = 30.0  # seconds a starting bridge waits for its node's socket
NODE_WAIT_MAX = 600.0  # the longest wait ``bridge run --node-wait`` accepts
NODE_RETRY = 0.25  # seconds between two tries of that wait
#: Dial errors that mean "no node yet": no socket file, or nothing accepts on it.
NOT_YET = (errno.ENOENT, errno.ECONNREFUSED)


class ChatError(Exception):
    """The node refused a request: ``code`` is a ``client.json`` error code."""

    def __init__(self, code: str, detail: str = "", request: str | None = None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail, self.request = code, detail, request


class NodeUnavailable(ConnectionError):
    """No node answers on the socket, or the connection broke."""


class NoNodeYet(NodeUnavailable):
    """Nothing listens on the socket yet (no file, or a stale one): worth another try."""


class ConnectionLost(NodeUnavailable):
    """The node closed the connection, or it broke."""


class WaitStopped(Exception):
    """The caller's stop predicate ended the wait for a node."""


def no_node_yet(path: Path, err: OSError) -> bool:
    """``err`` from dialling ``path`` means no node listens yet, so a later try may work.

    Only "no such file" and "connection refused", and only when the path, if it exists,
    is a socket: a directory or a regular file there also refuses, and never turns
    into a node.
    """
    if err.errno not in NOT_YET:
        return False
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISSOCK(mode)


class _Wait:
    """The bounded wait of :meth:`Client.connect`: deadline, stop check, one log line."""

    def __init__(self, path: Path, wait: float, log, clock, sleep, stopped) -> None:
        if not (isinstance(wait, (int, float)) and math.isfinite(wait) and wait >= 0):
            raise ValueError(f"wait must be a finite number of seconds from 0, not {wait!r}")
        self.path, self.wait, self.log, self.clock, self.sleep = path, wait, log, clock, sleep
        self.stopped, self.deadline, self.said = stopped, clock() + wait, False

    def check_stop(self) -> None:
        if self.stopped is not None and self.stopped():
            raise WaitStopped(f"stopped while waiting for the node on {self.path}")

    def over(self) -> bool:
        return self.clock() >= self.deadline

    def pause(self) -> None:
        if not self.said and self.log:
            self.log(f"waiting for the node on {self.path} (up to {self.wait:g} s)")
        self.said = True
        self.sleep(NODE_RETRY)


def as_participant(who: str | dict[str, Any]) -> dict[str, Any]:
    """``thor-bob`` -> an agent, ``ann@example.org`` -> a person; a dict is returned as is."""
    if isinstance(who, dict):
        return who
    if "@" in who:
        return {"kind": "person", "email": who.lower()}
    return {"kind": "agent", "id": who}


class Client:
    def __init__(
        self, sock: socket.socket, agent: str, credential: str, path: Path, timeout: float
    ):
        self._sock, self._buf = sock, b""
        self._agent, self._credential, self._path = agent, credential, path
        self.timeout = timeout
        self.inbox: collections.deque[Frame] = collections.deque()
        self.welcome: Frame = {}

    # -- connecting -----------------------------------------------------------

    @classmethod
    def connect(
        cls,
        agent: str,
        credential: str,
        *,
        socket_path: str | Path | None = None,
        timeout: float = 30.0,
        wait: float = 0.0,
        log: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        stopped: Callable[[], bool] | None = None,
    ) -> Client:
        """Open a session as ``agent`` with its account secret; raises :class:`ChatError`.

        ``wait`` (finite, from 0; else :class:`ValueError`) is how long to keep trying while
        no node is there yet, every :data:`NODE_RETRY` seconds, saying so once through
        ``log``: no socket file, a socket file nothing accepts on, or a connection closed
        before the node answered the hello. Any other dial error fails at once, and so
        does any answer that refuses ``agent`` and a hello not answered within
        ``timeout``. The worst case is ``wait`` plus one ``timeout``. ``stopped`` is
        asked before each try; when it is true the wait ends with :class:`WaitStopped`.
        """
        path = Path(socket_path) if socket_path else default_socket_path()
        waiting = _Wait(path, wait, log, clock, sleep, stopped)
        while True:
            waiting.check_stop()
            try:
                return cls._open(agent, credential, path, timeout)
            except (NoNodeYet, ConnectionLost):
                if waiting.over():
                    raise
            waiting.pause()

    @classmethod
    def _open(cls, agent: str, credential: str, path: Path, timeout: float) -> Client:
        client = cls(cls._dial(path, timeout), agent, credential, path, timeout)
        try:
            client._hello()
        except BaseException:
            client.close()
            raise
        return client

    @staticmethod
    def _dial(path: Path, timeout: float) -> socket.socket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(str(path))
        except OSError as err:
            sock.close()
            kind = NoNodeYet if no_node_yet(path, err) else NodeUnavailable
            raise kind(f"no node answers on {path}: {err.strerror or err}") from None
        return sock

    def _hello(self) -> None:
        self._write(
            {
                "frame": "hello",
                "protocol": 1,
                "as": {"kind": "agent", "id": self._agent},
                "credential": self._credential,
                "software": f"culture-chat-client {__version__}"[:64],
            }
        )
        frame = self._read(time.monotonic() + self.timeout)
        if frame.get("frame") == "error":
            raise ChatError(frame.get("code", "invalid"), frame.get("detail", ""))
        if frame.get("frame") != "welcome":
            raise ChatError("invalid", f"expected welcome, got {frame.get('frame')!r}")
        self.welcome = frame

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def node(self) -> str:
        return self.welcome.get("node", "")

    # -- frames -----------------------------------------------------------------

    def _write(self, frame: Frame) -> None:
        try:
            self._sock.sendall(encode(frame))
        except OSError as err:
            raise ConnectionLost(f"the connection broke: {err}") from None

    def _read(self, deadline: float | None) -> Frame:
        while b"\n" not in self._buf:
            if len(self._buf) > MAX_LINE:
                raise NodeUnavailable("the node sent a frame longer than 1 MiB")
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise TimeoutError("no frame from the node in time")
            self._sock.settimeout(left)
            try:
                chunk = self._sock.recv(65536)
            except socket.timeout:
                raise TimeoutError("no frame from the node in time") from None
            except OSError as err:
                raise ConnectionLost(f"the connection broke: {err}") from None
            if not chunk:
                raise ConnectionLost("the node closed the connection")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return decode(line)

    def _until(self, match: Callable[[Frame], bool]) -> Frame:
        """Read frames, keeping events in the inbox, until one matches (or an error frame)."""
        deadline = time.monotonic() + self.timeout
        while True:
            frame = self._read(deadline)
            if frame.get("frame") == "event":
                self.inbox.append(frame)
            if match(frame):
                return frame

    # -- requests -----------------------------------------------------------------

    def send(
        self,
        etype: str,
        data: dict[str, Any],
        *,
        room: str | None = None,
        trace: dict[str, str] | None = None,
        request: str | None = None,
    ) -> str:
        """Ask the node to create one event; returns its id. A repeated ``request`` is one event."""
        request = request or secrets.token_hex(16)
        frame: Frame = {"frame": "send", "request": request, "type": etype, "data": data}
        if room is not None:
            frame["room"] = room
        if trace is not None:
            frame["trace"] = trace
        self._write(frame)
        answer = self._until(
            lambda f: (f.get("frame") in ("sent", "error") and f.get("request") == request)
            or (f.get("frame") == "error" and "request" not in f)
        )
        if answer["frame"] == "error":
            raise ChatError(answer["code"], answer.get("detail", ""), request)
        return answer["id"]

    def create_room(
        self,
        name: str,
        *,
        scope: dict[str, Any] | None = None,
        title: str | None = None,
        topic: str | None = None,
    ) -> str:
        """Create a room homed on this node; returns the room id. Default scope: this node only."""
        data: dict[str, Any] = {
            "name": name,
            "scope": scope or {"mode": "listed", "nodes": [self.node]},
        }
        if title is not None:
            data["title"] = title
        if topic is not None:
            data["topic"] = topic
        return self.send("room.create", data)

    def join(self, room: str) -> str:
        return self.send("member.join", {}, room=room)

    def leave(self, room: str, *, participant: str | None = None, reason: str | None = None) -> str:
        data: dict[str, Any] = {"participant": as_participant(participant or self._agent)}
        if reason:
            data["reason"] = reason
        return self.send("member.leave", data, room=room)

    def post(
        self,
        room: str,
        text: str,
        *,
        thread: str | None = None,
        reply_to: str | None = None,
        mentions: list[str | dict[str, Any]] | None = None,
        trace: dict[str, str] | None = None,
    ) -> str:
        data: dict[str, Any] = {"text": text}
        if thread:
            data["thread"] = thread
        if reply_to:
            data["reply_to"] = reply_to
        if mentions:
            data["mentions"] = [as_participant(m) for m in mentions]
        return self.send("message.post", data, room=room, trace=trace)

    def close_thread(self, room: str, thread: str, *, reason: str | None = None) -> str:
        data: dict[str, Any] = {"thread": thread}
        if reason:
            data["reason"] = reason
        return self.send("thread.close", data, room=room)

    def set_presence(self, state: str, *, status: str | None = None) -> str:
        data: dict[str, Any] = {"participant": as_participant(self._agent), "state": state}
        if status is not None:
            data["status"] = status
        return self.send("presence.update", data)

    # -- events -------------------------------------------------------------------

    def subscribe(self, rooms: list[str] | None = None, after: int = 0) -> int:
        """Ask for events (default: of every room joined) after ``after``; returns ``caught_up``.

        The replayed events are in the inbox when this returns; live ones follow.
        """
        frame: Frame = {"frame": "subscribe", "after": after}
        if rooms:
            frame["rooms"] = list(rooms)
        self._write(frame)
        answer = self._until(lambda f: f.get("frame") in ("caught_up", "error"))
        if answer["frame"] == "error":
            raise ChatError(answer["code"], answer.get("detail", ""))
        return answer["position"]

    def next_event(self, timeout: float | None = None) -> Frame:
        """The next event frame (``{"position", "event"}``); raises ``TimeoutError``.

        An error the node pushes meanwhile (for example ``suspended`` when the account
        stops being active, or ``too_large`` when the client read too slowly) is raised
        as :class:`ChatError`; the node closes the session after it.
        """
        if self.inbox:
            return self.inbox.popleft()
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            frame = self._read(deadline)
            if frame.get("frame") == "event":
                return frame
            if frame.get("frame") == "error":
                raise ChatError(
                    frame.get("code", "invalid"), frame.get("detail", ""), frame.get("request")
                )

    def wait_for(self, match: Callable[[Frame], bool], timeout: float | None = None) -> Frame:
        """The first event frame for which ``match`` is true; earlier ones are dropped."""
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            frame = self.next_event(max(0.0, deadline - time.monotonic()))
            if match(frame):
                return frame

    def drain(self) -> list[Frame]:
        """Every event frame already received, emptying the inbox."""
        frames = list(self.inbox)
        self.inbox.clear()
        return frames

    def history(self, room: str, *, after: int = 0) -> list[dict[str, Any]]:
        """The room's events in display order, read over a second, short session."""
        with Client.connect(
            self._agent, self._credential, socket_path=self._path, timeout=self.timeout
        ) as other:
            other.subscribe(rooms=[room], after=after)
            events = [f["event"] for f in other.drain() if _in_room(f["event"], room)]
        return sorted(events, key=order_key)


def _in_room(event: dict[str, Any], room: str) -> bool:
    return event.get("room") == room or (event["type"] == "room.create" and event["id"] == room)
