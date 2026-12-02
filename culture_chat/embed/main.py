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

from culture_chat.client import ChatError
from culture_chat.db import DatabaseError
from culture_chat.embed.follow import Follower, Message
from culture_chat.embed.gateway import EMBED_SECONDS, MODEL, Gateway, GatewayError
from culture_chat.embed.vectors import Vectors
from culture_chat.observe.files import EMBED_FILE, Reporter
from culture_chat.service.failures import logged_reason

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
    #: The state directory, where the program tells ``status`` and ``doctor`` how it stands.
    state: Path | None = None


class Embedder:
    def __init__(self, settings: Settings, log: Callable[[str], None], limit: int = QUEUE):
        self.settings, self.log, self.limit = settings, log, limit
        self.gateway = Gateway(settings.gateway, settings.key)
        self.follower = Follower(settings.node_socket, settings.account, settings.credential)
        self.vectors = Vectors(settings.dsn)
        self.queue: collections.deque[Message] = collections.deque()
        self.holding = False
        self.failing: str | None = None
        self.reason = ""  # why the gateway said hold, while it does
        self.reporter: Reporter | None = None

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
            self._report()
            outcome = self._drain()
        except (ChatError, OSError) as err:  # OSError: no node, a lost one, a timeout
            return self._failed(f"the node could not be read: {type(err).__name__}")
        except DatabaseError as err:
            return self._failed(logged_reason(err, self.log))
        except GatewayError as err:
            return self._failed(f"a message was not embedded and will be tried again: {err}")
        if self.failing is not None:
            self.log("working again")
            self.failing = None
        self._report()
        return outcome

    def _report(self) -> None:
        """Tell ``status`` and ``doctor`` how many wait and whether the gateway said hold."""
        if self.reporter is not None:
            self.reporter.put(
                {
                    "waiting": len(self.queue),
                    "waiting_at_least": len(self.queue) >= self.limit,
                    "holding": self.holding,
                    "hold_reason": self.reason[:200] if self.holding else None,
                    "failing": None if self.failing is None else self.failing[:200],
                }
            )

    def _failed(self, why: str) -> str:
        if why != self.failing:  # once per kind of failure, not every pass
            self.log(why)
        self.failing = why
        self._report()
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
                self.reason = admission.reason
                self._report()
                return "hold"
            if self.holding:
                self.log("the gateway's hold ended")
                self.holding = False
            self._embed(self.queue[0])
            self.queue.popleft()
            self._report()
        return "done"

    def _embed(self, message: Message) -> None:
        if self.reporter is not None:  # the loop's progress, before a call bounded at 30 s
            self.reporter.progress(EMBED_SECONDS + self.settings.interval_s)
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
        reporter = None if settings.state is None else Reporter(settings.state, EMBED_FILE)
        embedder.reporter = reporter
        if reporter is not None:
            reporter.start()
        try:
            while not stop.is_set():
                if reporter is not None:  # the loop's progress: a pass, then the wait
                    reporter.progress(settings.interval_s)
                embedder.step()
                stop.wait(settings.interval_s)
        finally:
            if reporter is not None:
                reporter.stop()
