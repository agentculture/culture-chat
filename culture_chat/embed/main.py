"""The embed program's loop: read the named rooms' new messages, embed them one at a time.

A pass (:meth:`Embedder.step`):

1. put back in the queue the set-aside messages whose long wait has passed, and read up to the
   queue's free room of new messages from the node (``follow``), dropping those that already
   have a vector (``vectors.known``: a vector of any model, as the table keeps one vector per
   message id, so a change of the configured model does not embed old messages again);
2. for each message in the queue whose wait (``retry``) is over, in order: read the gateway's
   admission signal; on anything but a fresh admit, stop the pass (nothing is sent); else send
   the one embedding request and write its vector. There is never more than one request in
   flight;
3. save each room's position, held back before its earliest message not embedded yet.

A failure of one message (``retry``) counts an attempt against it and the queue moves on; after
``retry.MAX_ATTEMPTS`` it is set aside. A failure of the gateway as a whole, of the node or of
the database ends the pass, and the next pass tries again, counting nothing against a message.
Any other error in a pass is counted as a failed pass (its type logged), never the end of the
program. The loop (:func:`run`) waits ``interval_s`` between passes and ends within about
``gateway.WATCH_SECONDS`` of its stop being set, a request to the gateway or a replay from the
node in flight included. Log lines name message ids, rooms and reasons, never a message's text.
"""

from __future__ import annotations

import collections
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from culture_chat.client import ChatError
from culture_chat.db import DatabaseError
from culture_chat.embed.config import MODEL, PROMPT_NAME
from culture_chat.embed.follow import Follower, Message
from culture_chat.embed.gateway import (
    EMBED_SECONDS,
    MESSAGE,
    SUSPECT,
    WIDE,
    Gateway,
    GatewayError,
)
from culture_chat.embed.positions import Positions
from culture_chat.embed.retry import ASIDE_MAX, GATEWAY_STREAK, Ledger
from culture_chat.embed.vectors import VectorRefused, Vectors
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
    #: The state directory, where the program tells ``status`` and ``doctor`` how it stands
    #: and keeps each room's position (``positions.POSITIONS_FILE``).
    state: Path | None = None
    #: The model asked for and written with each vector, and the request's ``prompt_name``
    #: (``None``: none sent); ``config.EmbedConfig``'s.
    model: str = MODEL
    prompt_name: str | None = PROMPT_NAME


class Embedder:
    def __init__(
        self,
        settings: Settings,
        log: Callable[[str], None],
        limit: int = QUEUE,
        stop: threading.Event | None = None,
    ):
        self.settings, self.log, self.limit = settings, log, limit
        self.stop = stop
        self.gateway = Gateway(
            settings.gateway, settings.key, stop, settings.model, settings.prompt_name
        )
        self.positions = Positions(settings.state, log)
        self.follower = Follower(
            settings.node_socket,
            settings.account,
            settings.credential,
            positions=self.positions,
            log=log,
            stop=stop,
        )
        self.vectors = Vectors(settings.dsn)
        self.queue: collections.deque[Message] = collections.deque()
        self.ledger = Ledger()
        self.holding = False
        self.failing: str | None = None
        self.failed_passes = 0
        self.reason = ""  # why the gateway said hold, while it does
        self.reporter: Reporter | None = None

    def __enter__(self) -> Embedder:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.vectors.close()

    def step(self) -> str:
        """One pass; returns ``done``, ``hold``, ``stopped`` or ``failed``."""
        try:
            self._fill()
            self._report()
            outcome = self._drain()
        except (ChatError, OSError) as err:  # OSError: no node, a lost one, a timeout
            return self._failed(f"the node could not be read: {type(err).__name__}")
        except DatabaseError as err:
            return self._failed(logged_reason(err, self.log))
        except GatewayError as err:
            return self._failed(f"the gateway failed; no message is blamed: {err}")
        except Exception as err:  # a pass never ends the program: counted, its type logged
            return self._failed(f"the pass failed unexpectedly: {type(err).__name__}")
        finally:
            self._save()
        if self.failing is not None:
            self.log("working again")
            self.failing = None
        self._report()
        return outcome

    def document(self) -> dict[str, Any]:
        """What ``status`` and ``doctor`` are told: counts, yes/no and reasons, never a text."""
        return {
            "model": self.settings.model,
            "waiting": len(self.queue),
            "waiting_at_least": len(self.queue) >= self.limit,
            "set_aside": len(self.ledger.aside),
            "holding": self.holding,
            "hold_reason": self.reason[:200] if self.holding else None,
            "failing": None if self.failing is None else self.failing[:200],
            "failed_passes": self.failed_passes,
        }

    def _report(self) -> None:
        if self.reporter is not None:
            self.reporter.put(self.document())

    def _failed(self, why: str) -> str:
        if why != self.failing:  # once per kind of failure, not every pass
            self.log(why)
        self.failing = why
        self.failed_passes += 1
        self._report()
        return "failed"

    def _save(self) -> None:
        """Keep each room's position, held back before its earliest message not embedded."""
        held: dict[str, int] = {}
        waiting = [*self.queue, *(aside.message for aside in self.ledger.aside.values())]
        for message in waiting:
            if message.position > 0:
                held[message.room] = min(held.get(message.room, message.position), message.position)
        self.positions.save({room: position - 1 for room, position in held.items()})

    def _fill(self) -> None:
        self.queue.extend(self.ledger.due_again())
        free = self.limit - len(self.queue)
        if free <= 0:
            return
        found = self.follower.read(free)
        known = self.vectors.known([m.id for m in found])
        queued = {m.id for m in self.queue} | set(self.ledger.aside)
        self.queue.extend(m for m in found if m.id not in known and m.id not in queued)

    def _drain(self) -> str:
        for message in tuple(self.queue):  # a copy: the loop removes from the queue
            if self.stop is not None and self.stop.is_set():
                return "stopped"
            if not self.ledger.due(message):
                continue
            if not self._admitted():
                return "hold"
            if self._embed(message):
                self.queue.remove(message)
            self._report()
        return "done"

    def _admitted(self) -> bool:
        admission = self.gateway.admission()
        if not admission.admit:
            if not self.holding:
                self.log(f"not sending: {admission.reason}; {len(self.queue)} waiting")
            self.holding = True
            self.reason = admission.reason
            self._report()
            return False
        if self.holding:
            self.log("the gateway's hold ended")
            self.holding = False
        return True

    def _embed(self, message: Message) -> bool:
        """Whether the queue is done with ``message``: written, or set aside."""
        if self.reporter is not None:  # the loop's progress, before a call bounded at 30 s
            self.reporter.progress(EMBED_SECONDS + self.settings.interval_s)
        try:
            vector = self.gateway.embed(message.text)
            self.vectors.write(message.id, message.room, vector, self.settings.model)
        except GatewayError as err:
            return self._gateway_failed(message, err)
        except VectorRefused as err:
            self.ledger.streak.clear()  # the gateway answered
            return self._missed(message, f"the database refused its vector: {err}")
        self.ledger.succeeded(message)
        return True

    def _gateway_failed(self, message: Message, err: GatewayError) -> bool:
        if err.kind == WIDE:
            raise err
        if err.kind == SUSPECT and self.ledger.suspect(message):
            raise GatewayError(
                f"{GATEWAY_STREAK} different messages in a row failed ({err}): the gateway "
                "is taken to be failing"
            ) from None
        if err.kind == MESSAGE:
            self.ledger.streak.clear()  # the gateway answered
        return self._missed(message, str(err), permanent=err.permanent)

    def _missed(self, message: Message, why: str, *, permanent: bool = False) -> bool:
        where = f"message {message.id} of room {message.room}"
        aside = self.ledger.failed(message, why, permanent=permanent)
        if aside is None:
            self.log(f"{where} was not embedded ({why}); it is tried again later")
            return False
        self.log(f"{where} was not embedded and is set aside: {why}")
        dropped = self.ledger.overflow()
        if dropped is not None:
            self.log(
                f"message {dropped.message.id} of room {dropped.message.room} left the set-aside "
                f"list (more than {ASIDE_MAX}): it is not tried again"
            )
        return True


def run(settings: Settings, log: Callable[[str], None], stop: threading.Event) -> None:
    """Passes until ``stop`` is set, ``interval_s`` apart. A crash (an exception that ends the
    loop) is written as one to the status file before it is raised on."""
    with Embedder(settings, log, stop=stop) as embedder:
        reporter = None if settings.state is None else Reporter(settings.state, EMBED_FILE)
        embedder.reporter = reporter
        if reporter is not None:
            reporter.start()
        crash: str | None = None
        try:
            while not stop.is_set():
                if reporter is not None:  # the loop's progress: a pass, then the wait
                    reporter.progress(settings.interval_s)
                embedder.step()
                stop.wait(settings.interval_s)
        except BaseException as err:
            crash = type(err).__name__
            raise
        finally:
            if reporter is not None:
                if crash is not None:
                    reporter.put(dict(embedder.document(), crashed=crash), force=True)
                reporter.stop()
