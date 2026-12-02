"""What one signed-in session may reach: the node's side of the four access rules.

The rules (culture-agents spec 2026-11-30 claim c8, design record Decision 4), as the node
applies them at the moment of each event, from its copy of the registry (no I/O):

1. **Guests** reach only rooms marked as sandbox, and send only an allow-list of event
   types and frames (``rules.GUEST_TYPES``, ``rules.GUEST_FRAMES``). Guests are **off** in
   this delivery: no variable, flag or file builds a :class:`Guests` policy, so no session
   is a guest; only a test that builds a :class:`~culture_chat.server.main.Server` in its
   own process passes one.
2. **A person** reaches a room only while holding a grant for it; a removed grant stops
   delivery on an open session with the next refresh of the copy.
3. **A personal agent** (an agent account with an owner, ``accounts owner``) reaches only
   the rooms its person holds a grant for, and takes a mention only from that person: a
   message that mentions it from anyone else is not sent to it. Version 1 has no direct
   messages, so the rule is built for mentions only.
4. **One registry feeds every surface**: every decision here and in ``rules.py`` reads
   the same copy, whichever program opened the session.

A :class:`Reach` limits every delivery path (``delivery.Subscription``) and every send
(``rules.Asker.may_use``); an agent with no owner has none and is limited only by the
rooms' own rules, as in version 1.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from culture_chat.server.accounts import AccountsFileError
from culture_chat.server.rules import AGENT, GUEST, PERSON, PERSONAL, Asker

if TYPE_CHECKING:
    from culture_chat.server.session import Session


@dataclass
class Guests:
    """Rule 1's policy: who is a guest and which rooms are the sandbox. Off: never built."""

    people: set[str] = field(default_factory=set)
    sandbox: set[str] = field(default_factory=set)


class Reach:
    """The rooms a limited session may reach now, and whose mention it takes."""

    def __init__(
        self, room_ok: Callable[[str | None], bool], mention_from: dict[str, Any] | None = None
    ):
        self.room_ok = room_ok
        #: For a personal agent: the only participant whose mention reaches it.
        self.mention_from = mention_from

    def takes(self, event: dict[str, Any], me: dict[str, Any]) -> bool:
        """``False`` for a post that mentions a personal agent, sent by anyone but its person."""
        if self.mention_from is None or event.get("type") != "message.post":
            return True
        mentioned = me in (event.get("data") or {}).get("mentions", [])
        return not mentioned or event.get("sender") == self.mention_from


def role(session: Session) -> str:
    if session.guest:
        return GUEST
    if session.person is not None:
        return PERSON
    return PERSONAL if session.owner is not None else AGENT


def reach(session: Session) -> Reach | None:
    """The session's reach, or ``None`` for an agent with no owner (every room's rules)."""
    server = session.server
    if session.guest:
        sandbox = server.guests.sandbox
        return Reach(lambda room: room in sandbox)
    email = session.person or session.owner
    if email is None:
        return None
    mention_from = {"kind": "person", "email": email} if session.person is None else None
    registry = server.registry
    if registry is None:  # no registry, no grants: a personal agent reaches no room
        return Reach(lambda room: False, mention_from)
    return Reach(lambda room: registry.may_see(email, room), mention_from)


def may_see(session: Session, room: str | None) -> bool:
    """Whether the session may use ``room`` now: the one test every query shares with delivery
    and the send rules (``Reach.room_ok``). An agent with no owner has no reach: every room."""
    limit = session.reach
    return True if limit is None else limit.room_ok(room)


def asker(session: Session) -> Asker:
    """The session as the send rules read it."""
    limit = session.reach
    agent = role(session) == AGENT
    return Asker(
        session.participant,
        role(session),
        limit.room_ok if limit is not None else None,
        session.is_bridge if agent else _no,
        (lambda: _compactor(session)) if agent else _no,
        (lambda: creator(session) is not None) if not agent else _no,
    )


def creator(session: Session) -> str | None:
    """The email whose grant a room this session creates is recorded for (a person's own, or a
    personal agent's person's), while that person is approved and the node has a registry to
    hold the grant; else ``None``. An agent with no owner creates by the rooms' own rules."""
    email = session.person or session.owner
    registry = session.server.registry
    if email is None or registry is None or not registry.approved(email):
        return None
    return email


def _no() -> bool:
    return False


def _compactor(session: Session) -> bool:
    """The compactor mark as the file says now; while it cannot be read, the last known."""
    try:
        session.compactor = session.server.accounts.is_compactor(session.agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
    return session.compactor


def owner(session: Session, agent: str) -> str | None:
    """The account's owner as the file says now; while it cannot be read, the session's."""
    try:
        return session.server.accounts.owner_of(agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return session.owner
