"""The compact program's loop: read the named rooms, compact one stretch at a time.

A pass (:meth:`Compactor.step`) opens one session to the node as the compactor account, at
client protocol 2:

1. the ``rooms`` query lists the rooms its mark names; it works only on those homed on this node
   (a compaction is written on the room's home node only), joining each it has not joined;
2. each such room is read on from the last position read (its :class:`~load.Context`);
3. the asks that wait (``asks``) are taken up first, oldest first; then every room whose
   messages after its last compaction pass its budget. For each: the stretch (the oldest
   messages after the last compaction, leaving the newest ``keep``, at most ``request``) is read
   again with its text, the gateway's admission is read, and only on a fresh admit is the one
   request sent; its answer is sent to the node as a ``room.compaction``. On anything but an
   admit the pass ends and nothing is sent; the asks stay and wait.

So there is never more than one request in flight, and none while the gateway says hold or its
status cannot be read. An ask for a room the mark does not name, a room homed elsewhere, or a
room with nothing to compact is dropped with a log line. Log lines name rooms, ids and reasons,
never a message's text or the compressed text.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from culture_chat.client import ChatError
from culture_chat.compact import asks
from culture_chat.compact.attempts import Attempts
from culture_chat.compact.config import REQUEST, Budgets
from culture_chat.compact.gateway import CHAT_SECONDS, ChatGateway
from culture_chat.compact.load import Budget, Context, Entry
from culture_chat.compact.stretch import INSTRUCTIONS, clean, transcript
from culture_chat.embed.gateway import GatewayError
from culture_chat.observe.files import COMPACT_FILE, Reporter
from culture_chat.query_client import QueryClient

NODE_SECONDS = 30.0
#: After a pass the gateway ended over the key or the model's route (``GatewayError.not_request``),
#: the wait before the program does anything again, in seconds: doubled when the pass after it
#: ends the same way, at most :data:`PAUSE_MAX_S`; a pass that ends any other way starts it over.
#: A request holds a whole stretch, so it is not sent again every pass while the answer would be
#: the same. In memory: a restart ends the pause.
PAUSE_S = 30.0
PAUSE_MAX_S = 300.0


@dataclass
class Settings:
    node_socket: Path
    account: str
    credential: str = field(repr=False)
    key: str = field(repr=False)
    asks_dir: Path = Path(".")
    gateway: tuple[str, int] = ("127.0.0.1", 0)
    model: str = ""
    interval_s: float = 5.0
    keep: int = 10
    budgets: Budgets = field(default_factory=Budgets)
    request: Budget = REQUEST
    #: The state directory, where the program tells ``status`` and ``doctor`` how it stands.
    state: Path | None = None


class Hold(Exception):
    """The gateway said hold, or its status could not be read: the pass ends, nothing is sent."""


class Unread(Exception):
    """The stretch could not be read again from the node: a failure that may pass."""


class Compactor:
    def __init__(self, settings: Settings, log: Callable[[str], None]):
        self.settings, self.log = settings, log
        self.gateway = ChatGateway(settings.gateway, settings.key)
        self.contexts: dict[str, Context] = {}
        self.positions: dict[str, int] = {}
        self.holding = False
        self.reason = ""  # why the gateway said hold, while it does
        self.reporter: Reporter | None = None
        self.failing: str | None = None
        #: The pause the last pass set (0: it set none), and when it ends.
        self.pause_s, self.paused_until = 0.0, 0.0
        #: Per room: failures that may pass and permanent refusals, by stretch (``attempts``).
        self.attempts = Attempts()
        #: Per room, the load when "nothing to compact" was last logged (said once).
        self.quiet: dict[str, tuple[int, int]] = {}
        self.unjoinable: set[str] = set()
        #: What was said once about the asks' directory and files (``asks.pending``).
        self.said: set[str] = set()
        self._room_failure: str | None = None

    def step(self) -> str:
        """One pass; returns ``done``, ``hold`` or ``failed``."""
        if self.attempts.clock() < self.paused_until:
            return "failed"  # waiting out the pause: ``failing`` still says why
        before, self.pause_s = self.pause_s, 0.0  # only a pass that ends the same way doubles it
        try:
            with QueryClient.connect(
                self.settings.account,
                self.settings.credential,
                socket_path=self.settings.node_socket,
                timeout=NODE_SECONDS,
            ) as client:
                outcome = self._pass(client)
        except (ChatError, OSError) as err:  # OSError: no node, a lost one, a timeout
            return self._failed(f"the node could not be read: {type(err).__name__}")
        except GatewayError as err:
            again = "after a pause" if err.not_request else "on the next"
            outcome = self._failed(f"no compaction this pass, tried again {again}: {err}")
            if err.not_request:
                self._pause(before)
            return outcome
        except Exception as err:  # any other: logged by its type, the loop goes on
            return self._failed(f"an unexpected {type(err).__name__}; tried again next pass")
        if outcome == "failed":
            self.failing = self._room_failure
            self._report()
            return outcome
        if self.failing is not None:
            self.log("working again")
            self.failing = None
        self._report()
        return outcome

    def _pause(self, before: float) -> None:
        """Send nothing for twice the pause ``before`` this pass (at least :data:`PAUSE_S`, at
        most :data:`PAUSE_MAX_S`), and say for how long."""
        self.pause_s = min(PAUSE_MAX_S, max(PAUSE_S, before * 2))
        self.paused_until = self.attempts.clock() + self.pause_s
        self.log(f"nothing is sent for {self.pause_s:.0f} s")

    def state(self) -> dict:
        """What ``status`` and ``doctor`` are told: numbers, yes/no and short reasons."""
        return {
            "holding": self.holding,
            "hold_reason": self.reason[:200] if self.holding else None,
            "failing": None if self.failing is None else self.failing[:200],
            "set_aside": sum(1 for t in self.attempts.troubles.values() if t.set_aside),
        }

    def _report(self) -> None:
        """Tell ``status`` and ``doctor`` whether the gateway said hold, and how it is going."""
        if self.reporter is not None:
            self.reporter.put(self.state())

    def _failed(self, why: str) -> str:
        if why != self.failing:  # once per kind of failure, not every pass
            self.log(why)
        self.failing = why
        self._report()
        return "failed"

    # -- reading ------------------------------------------------------------------

    def _pass(self, client: QueryClient) -> str:
        mine = []
        for room in client.rooms():
            if room.get("home") == client.node and self._joined(client, room):
                mine.append(room["id"])
                self._read(client, room["id"])
        work = self._work(mine)
        if not work:
            self.holding = False  # nothing waits, so nothing is held back
        self._room_failure = None
        try:
            for room, ask in work:
                self._compact(client, room, ask)
        except Hold:
            return "hold"
        return "done" if self._room_failure is None else "failed"

    def _joined(self, client: QueryClient, room: dict) -> bool:
        """Whether the account is a member of ``room``, joining it first if not (a compaction
        needs its sender to be a member); ``False`` for a room it may not join (archived)."""
        if room.get("joined") is True:
            return True
        try:
            client.join(room["id"])
        except ChatError as err:
            if err.code != "not_permitted":
                raise
            if room["id"] not in self.unjoinable:  # said once
                self.log(f"room {room['id']} cannot be joined ({err.code}): not compacted")
            self.unjoinable.add(room["id"])
            return False
        return True

    def _read(self, client: QueryClient, room: str) -> None:
        """Read the room on from the last position read. Frames already waiting (live events of
        the subscription before, its own join among them) are dropped first: the replay sends
        them again in log order, and each position is taken once."""
        context = self.contexts.setdefault(room, Context())
        after = self.positions.get(room, 0)
        client.drain()
        head = client.subscribe([room], after=after)
        taken: set[int] = set()
        for frame in client.drain():
            event, position = frame.get("event") or {}, frame.get("position", 0)
            if event.get("room") == room and position > after and position not in taken:
                context.add(event, position)
                taken.add(position)
        self.positions[room] = max([head, *taken])

    def _work(self, mine: list[str]) -> list[tuple[str, asks.Ask | None]]:
        """The rooms to compact this pass: the asks first, then the rooms over their budget."""
        work: list[tuple[str, asks.Ask | None]] = []
        for ask in asks.pending(self.settings.asks_dir, self.log, self.said):
            if ask.room in mine:
                work.append((ask.room, ask))
                continue
            self.log(f"ask for room {ask.room} dropped: not a room of this node's mark here")
            asks.done(ask.path)
        asked = {room for room, _ in work}
        for room in mine:
            if room not in asked and self.contexts[room].tail_over(self.settings.budgets.of(room)):
                work.append((room, None))
        return work

    # -- compacting ---------------------------------------------------------------

    def _compact(self, client: QueryClient, room: str, ask: asks.Ask | None) -> None:
        settings = self.settings
        stretch = self.contexts[room].stretch(
            settings.keep, settings.request.messages, settings.request.chars
        )
        if not stretch:
            self._nothing(room, ask)
            return
        key = (stretch[0].id, stretch[-1].id)
        if not self.attempts.may_try(room, key, ask is not None):
            return  # waiting out its backoff, refused or set aside; an ask waits
        try:
            self._send(client, room, ask, stretch)
        except (Hold, ChatError, OSError):
            raise  # the gateway said hold, or the node's session is lost: the pass ends
        except GatewayError as err:
            if err.not_request:
                raise  # the key or the model's route, not this stretch: the pass ends
            self._passing(room, ask, key, str(err))
        except Unread as err:
            self._passing(room, ask, key, str(err))
        except Exception as err:  # unexpected: counted as one that may pass
            self._passing(room, ask, key, f"an unexpected {type(err).__name__}")

    def _send(
        self, client: QueryClient, room: str, ask: asks.Ask | None, stretch: list[Entry]
    ) -> None:
        settings = self.settings
        key = (stretch[0].id, stretch[-1].id)
        events = self._texts(client, room, stretch)
        self._admitted()
        if self.reporter is not None:  # the loop's progress, before a call bounded at 120 s
            self.reporter.progress(CHAT_SECONDS + settings.interval_s)
        try:
            text = clean(self.gateway.compress(settings.model, INSTRUCTIONS, transcript(events)))
        except GatewayError as err:
            if not err.permanent:
                raise
            self._refused(room, ask, key, f"the gateway refused it: {err}")
            return
        if not text.strip():
            raise GatewayError("the gateway's answer holds no text once cleaned")
        data = {"first": key[0], "last": key[1], "model": settings.model}
        try:
            sent = client.send("room.compaction", dict(data, text=text), room=room)
        except ChatError as err:
            self._refused(room, ask, key, f"the node refused it: {err.code}")
            return
        self.attempts.done(room)
        why = "over its budget" if ask is None else f"asked by {ask.by}"
        self._finish(ask, f"room {room}: {len(stretch)} messages compacted as {sent} ({why})")

    def _nothing(self, room: str, ask: asks.Ask | None) -> None:
        """Nothing to compact: an ask is dropped with a line; by itself, said once per load."""
        line = f"room {room}: nothing to compact (at most {self.settings.keep} new)"
        if ask is not None:
            self._finish(ask, line)
            return
        load = self.contexts[room].load
        if self.quiet.get(room) != (load.messages, load.chars):
            self.quiet[room] = (load.messages, load.chars)
            self.log(line)

    def _passing(self, room: str, ask: asks.Ask | None, key: tuple[str, str], why: str) -> None:
        """A failure that may pass: counted against the stretch, then the next room."""
        then = self.attempts.failed(room, key)
        line = f"room {room} was not compacted ({why[:200]}): {then}"
        self._room_failure = line
        if self.attempts.set_aside(room, key):
            self._finish(ask, line)  # the ask is dropped: the operator asks again
        else:
            self.log(line)

    def _texts(self, client: QueryClient, room: str, stretch: list[Entry]) -> list[dict]:
        """The stretch's messages with their text, read again from the node."""
        wanted = {entry.id for entry in stretch}
        client.drain()
        client.subscribe([room], after=max(0, min(e.position for e in stretch) - 1))
        found = {}
        for frame in client.drain():
            event = frame.get("event") or {}
            if event.get("id") in wanted:
                found[event["id"]] = event
        if len(found) != len(wanted):
            raise Unread("the stretch could not be read again from the node")
        return list(found.values())

    def _admitted(self) -> None:
        admission = self.gateway.admission()
        if not admission.admit:
            if not self.holding:
                self.log(f"not sending: {admission.reason}")
            self.holding = True
            self.reason = admission.reason
            self._report()
            raise Hold()
        if self.holding:
            self.log("the gateway's hold ended")
            self.holding = False

    def _refused(self, room: str, ask: asks.Ask | None, key: tuple[str, str], why: str) -> None:
        self.attempts.refuse(room, key)
        self._finish(ask, f"room {room} was not compacted: {why}")

    def _finish(self, ask: asks.Ask | None, line: str) -> None:
        self.log(line)
        if ask is not None:
            asks.done(ask.path)


def run(settings: Settings, log: Callable[[str], None], stop: threading.Event) -> None:
    """Passes until ``stop`` is set, ``interval_s`` apart."""
    compactor = Compactor(settings, log)
    reporter = None if settings.state is None else Reporter(settings.state, COMPACT_FILE)
    compactor.reporter = reporter
    if reporter is not None:
        reporter.start()
    crashed = None
    try:
        while not stop.is_set():
            if reporter is not None:  # the loop's progress: a pass, then the wait
                reporter.progress(settings.interval_s)
            compactor.step()
            stop.wait(settings.interval_s)
    except BaseException as err:
        crashed = type(err).__name__
        raise
    finally:
        if reporter is not None:
            reporter.stop()
            if crashed is not None:  # written after the stop, so it never reads as a clean one
                reporter.put(dict(compactor.state(), crashed=crashed), force=True)
