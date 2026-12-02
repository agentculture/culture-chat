"""One node's core: originate (build, sign) an event, then commit (store, then deliver) it.

Where an event *arrives* (a client session today, a link to a peer later) is
kept out of here. Both paths end in :meth:`Node.commit`, which stores the event
durably and only then offers it to every listener, so no one is shown an event
this node could forget (protocol "The event envelope and id").
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from culture_chat import __version__
from culture_chat.protocol.contract import canonical_problem, problems
from culture_chat.protocol.framing import MAX_SIGNING_INPUT
from culture_chat.server.keys import NodeKey
from culture_chat.server.rules import Refusal
from culture_chat.store import AppendResult, Cursor, Store, StoredEvent, signing_input
from culture_chat.store.ids import MAX_SEQ

SOFTWARE = f"culture-chat {__version__}"[:64]

Listener = Callable[[StoredEvent], None]


class Node:
    """The node named ``name``: its store, its key, and who wants its newly stored events."""

    def __init__(self, name: str, store: Store, key: NodeKey):
        if store.node != name:
            raise ValueError(f"the store belongs to {store.node}, not {name}")
        self.name = name
        self.store = store
        self.key = key
        self.listeners: list[Listener] = []

    @property
    def epoch(self) -> str:
        return self.store.epoch

    @property
    def as_sender(self) -> dict[str, str]:
        return {"kind": "node", "node": self.name}

    def start(self) -> StoredEvent:
        """Originate this epoch's ``node.start`` (seq 1). Call once, before anything else."""
        return self.originate("node.start", self.as_sender, {"software": SOFTWARE})

    def originate(
        self,
        etype: str,
        sender: dict[str, Any],
        data: dict[str, Any],
        *,
        room: str | None = None,
        trace: dict[str, str] | None = None,
        request: tuple[str, str] | None = None,
        before: Callable[[str], Any] | None = None,
    ) -> StoredEvent:
        """Create, sign, store and deliver one event from this node.

        The caller has run the origin's checks (:mod:`.rules`). ``before`` is called with the new
        event's id just before it is stored and delivered (a room creator's grant is added to
        the registry's copy there, so the creator is sent its own room); what it returns, when
        callable, is called if the store then fails, so no grant is kept or written for a room
        that was never stored. Size and the
        canonical-JSON limits are checked here, before an id is drawn, so an event
        refused by a check leaves no gap in this epoch's sequence. A failure after the
        id is drawn (an event that does not validate, which raises ``RuntimeError``, or
        a store error) does leave one: the sequence number is not used again.
        """
        body: dict[str, Any] = {"v": 1, "type": etype, "sender": sender, "data": data}
        if room is not None:
            body["room"] = room
        if trace is not None:
            body["trace"] = trace
        found = canonical_problem(body)
        if found:
            raise Refusal("invalid", found)
        widest = dict(body, id=f"{self.name}.{self.epoch}.{MAX_SEQ}")
        widest["hlc"] = {"wall_ms": MAX_SEQ, "logical": 4294967295}
        if len(signing_input(widest)) > MAX_SIGNING_INPUT:
            raise Refusal("too_large", "the event's signing input is over 64 KiB")
        event = dict(body, id=self.store.next_id(), hlc=self.store.next_hlc())
        event["sig"] = self.key.sign(event)
        wrong = problems("event.json", event)
        if wrong:  # the checks above should make this impossible; never store such an event
            raise RuntimeError(f"built an event that does not validate: {wrong[0]}")
        undo = before(event["id"]) if before is not None else None
        try:
            result = self.store.append(event, request=request)
        except BaseException:
            if callable(undo):  # the event is not stored: nothing may stay prepared for it
                undo()
            raise
        self._offer(result, event)
        return StoredEvent(result.position, event)

    def commit(
        self,
        event: dict[str, Any],
        *,
        cursor: Cursor | None = None,
        request: tuple[str, str] | None = None,
    ) -> AppendResult:
        """Store an event (once per id), then offer it to every listener if it is new.

        The single place where an event becomes durable and visible; the link task
        calls it for an event it has verified, with that neighbour's cursor.
        """
        result = self.store.append(event, cursor=cursor, request=request)
        self._offer(result, event)
        return result

    def _offer(self, result: AppendResult, event: dict[str, Any]) -> None:
        """Offer a newly stored event to every listener (none when it was held already)."""
        if result.status == "stored":
            stored = StoredEvent(result.position, event)
            # A snapshot: a listener may add or remove listeners.
            for listener in tuple(self.listeners):
                listener(stored)
