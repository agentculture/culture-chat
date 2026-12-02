"""The embed program's loop: read the named rooms' new messages, embed them one at a time.

A pass (:meth:`Embedder.step`):

1. read up to the queue's free room of new messages from the node (``follow``), and drop those
   that already have a vector (``vectors.known``);
2. for the message at the head of the queue: read the gateway's admission signal; on anything
   but a fresh admit, stop the pass (nothing is sent); else send the one embedding request,
   write its vector, and take the next. There is never more than one request in flight.

A refusal of a message by the gateway (a 4xx other than 429) drops that message with a log line
naming its id; any other failure (the gateway, the node or the database) ends the pass and the
next pass tries again. The loop (:func:`run`) waits ``interval_s`` between passes. Log lines name
message ids, rooms and reasons, never a message's text.
"""

from __future__ import annotations

import collections
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from culture_chat.client import ChatError, NodeUnavailable
from culture_chat.db import DatabaseError
from culture_chat.embed.follow import Follower, Message
from culture_chat.embed.gateway import MODEL, Gateway, GatewayError
from culture_chat.embed.vectors import Vectors

#: The most messages held waiting for the gateway; more are read once these are done.
QUEUE = 1000


@dataclass
class Settings:
    node_socket: Path
    account: str
    credential: str = field(repr=False)
    dsn: str = field(repr=False)
    key: str = field(repr=False)
    gateway: tuple[str, int] = ("127.0.0.1", 0)
    interval_s: float = 5.0


class Embedder:
    def __init__(self, settings: Settings, log: Callable[[str], None], limit: int = QUEUE):
        self.settings, self.log, self.limit = settings, log, limit
        self.gateway = Gateway(settings.gateway, settings.key)
        self.follower = Follower(settings.node_socket, settings.account, settings.credential)
        self.vectors = Vectors(settings.dsn)
        self.queue: collections.deque[Message] = collections.deque()
        self.holding = False
        self.failing: str | None = None

    def __enter__(self) -> Embedder:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.vectors.close()

    def step(self) -> str:
        """One pass; returns ``done``, ``hold`` or ``failed``."""
        try:
            self._fill()
            outcome = self._drain()
        except (NodeUnavailable, ChatError, TimeoutError, OSError) as err:
            return self._failed(f"the node could not be read: {type(err).__name__}")
        except DatabaseError as err:
            return self._failed(str(err))
        except GatewayError as err:
            return self._failed(f"a message was not embedded and will be tried again: {err}")
        if self.failing is not None:
            self.log("working again")
            self.failing = None
        return outcome

    def _failed(self, why: str) -> str:
        if why != self.failing:  # once per kind of failure, not every pass
            self.log(why)
        self.failing = why
        return "failed"

    def _fill(self) -> None:
        free = self.limit - len(self.queue)
        if free <= 0:
            return
        found = self.follower.read(free)
        known = self.vectors.known([m.id for m in found])
        queued = {m.id for m in self.queue}
        self.queue.extend(m for m in found if m.id not in known and m.id not in queued)

    def _drain(self) -> str:
        while self.queue:
            admission = self.gateway.admission()
            if not admission.admit:
                if not self.holding:
                    self.log(f"not sending: {admission.reason}; {len(self.queue)} waiting")
                self.holding = True
                return "hold"
            if self.holding:
                self.log("the gateway's hold ended")
                self.holding = False
            self._embed(self.queue[0])
            self.queue.popleft()
        return "done"

    def _embed(self, message: Message) -> None:
        try:
            vector = self.gateway.embed(message.text)
        except GatewayError as err:
            if not err.permanent:
                raise
            self.log(f"message {message.id} of room {message.room} was not embedded: {err}")
            return
        self.vectors.write(message.id, message.room, vector, MODEL)


def run(settings: Settings, log: Callable[[str], None], stop: threading.Event) -> None:
    """Passes until ``stop`` is set, ``interval_s`` apart."""
    with Embedder(settings, log) as embedder:
        while not stop.is_set():
            embedder.step()
            stop.wait(settings.interval_s)
