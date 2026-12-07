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
   A grant has a level (owner's decision of 2026-12-02): ``read`` sees the room (delivery,
   replay, subscribe, the query frames, presence) and sends nothing into it, ``write`` is
   everything a grant allows; a personal agent is held to its person's level.
4. **One registry feeds every surface**: every decision here and in ``rules.py`` reads
   the same copy, whichever program opened the session.

A :class:`Reach` limits every delivery path (``delivery.Subscription``) and every send
(``rules.Asker.may_use`` for the room, ``rules.Asker.may_send`` for its level); an agent with
no owner has none and is limited only by the rooms' own rules, as in version 1. "May see" and
"may send" are the two decisions of one :class:`Reach`, and no other module holds a copy of
either.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from culture_chat.server import mentions
from culture_chat.server.accounts import UNUSABLE_OWNER, AccountsFileError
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
        self,
        room_ok: Callable[[str | None], bool],
        mention_from: dict[str, Any] | None = None,
        send_ok: Callable[[str | None], bool] | None = None,
        reader: bool = False,
    ):
        self.room_ok = room_ok
        #: A reader (the embed account) follows the rooms it names that ``room_ok`` allows,
        #: without joining them, and sends nothing (``delivery.Subscription``).
        self.reader = reader
        #: Whether the session may send into a room: its grant is at level ``write``. Without a
        #: level (a guest's sandbox), the room's own test.
        self.send_ok = send_ok if send_ok is not None else room_ok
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
    """The session's reach, or ``None`` for an agent with no owner (every room's rules).

    An account with the embed mark reaches only the rooms the mark names now (and, should it
    also have an owner, only those its person may see), and may send into none. An account with
    the compactor mark likewise reaches only the rooms its mark names now, as a member: it may
    join those and send into them (what it may send is the rule table's ``COMPACTOR_TYPES``)."""
    limit = _granted_reach(session)
    if session.embed:
        named = _named(session, "embed", limit)
        return Reach(named, None, _nowhere, reader=True)
    if session.compactor:
        named = _named(session, "compactor", limit)
        return Reach(named, None, named)
    return limit


def _named(session: Session, mark: str, limit: Reach | None) -> Callable[[str | None], bool]:
    """Whether a room is one the account's ``mark`` names now (read at each call; while the
    file cannot be read, the last known rooms), within ``limit`` if the account has one."""
    accounts = session.server.accounts
    read = accounts.embed_rooms if mark == "embed" else accounts.compactor_rooms

    def named(room: str | None) -> bool:
        try:
            session.mark_rooms = read(session.agent) or frozenset()
        except AccountsFileError as err:
            session.server.accounts_unusable(err)
        return room in session.mark_rooms and (limit is None or limit.room_ok(room))

    return named


def _granted_reach(session: Session) -> Reach | None:
    server = session.server
    if session.guest:
        sandbox = server.guests.sandbox
        return Reach(lambda room: room in sandbox)
    email = session.person or session.owner
    if email is None:
        return None
    mention_from = {"kind": "person", "email": email} if session.person is None else None
    registry = server.registry
    if registry is None or email == UNUSABLE_OWNER:  # no registry, or an owner mark that
        return Reach(_nowhere, mention_from, _nowhere)  # names no one: no room at all
    return Reach(
        lambda room: registry.may_see(email, room),
        mention_from,
        lambda room: registry.may_send(email, room),
    )


def may_see(session: Session, room: str | None) -> bool:
    """Whether the session may use ``room`` now: the one test every query shares with delivery
    and the send rules (``Reach.room_ok``). An agent with no owner has no reach: every room."""
    limit = session.reach
    return True if limit is None else limit.room_ok(room)


def granted(session: Session) -> set[str] | None:
    """Every room a person or personal agent may see by its grants now (a superset of none:
    exactly the rooms ``may_see`` admits, read from the same copy); ``None`` for a session
    not limited by grants (an agent with no owner, a guest), which ``may_see`` alone decides.
    The ``rooms`` query walks this set instead of every room when it is the smaller."""
    if session.guest:
        return None
    email = session.person or session.owner
    if email is None:
        return None
    registry = session.server.registry
    if registry is None or email == UNUSABLE_OWNER:
        return set()
    return registry.rooms(email)


def may_send(session: Session, room: str | None) -> bool:
    """Whether the session may send into ``room`` now: its grant is at level ``write``. The one
    test the send rules (``Reach.send_ok``) and the ``rooms`` query's ``writable`` share. An
    agent with no owner has no reach: the rooms' own rules decide, so it always may."""
    limit = session.reach
    return True if limit is None else limit.send_ok(room)


def asker(session: Session) -> Asker:
    """The session as the send rules read it.

    An agent signed in with no mark has no reach, yet a mark may be set on its account while the
    session is open (the node then closes the session, ``Server.why_stop``, within the watch
    interval). Until it does, the rules read the marks live: the compactor mark's rooms are the
    only rooms it may use, and with the embed mark it sends nothing (``rules.check``)."""
    limit = session.reach
    agent = role(session) == AGENT
    if limit is not None:
        may_use: Callable[[str | None], bool] | None = limit.room_ok
    else:
        may_use = (lambda room: _marked_room(session, room)) if agent else None
    return Asker(
        session.participant,
        role(session),
        may_use,
        session.is_bridge if agent else _no,
        (lambda: _compactor(session)) if agent else _no,
        (lambda: creator(session) is not None) if not agent else _no,
        limit.send_ok if limit is not None else None,
        (lambda: _embed_now(session)) if agent else _no,
        mentions.problem_for(session),
    )


def marks_changed(session: Session) -> bool:
    """Whether the embed or the compactor mark appeared on, or disappeared from, the account of
    an open agent session since it signed in (a session's reach is decided once, at sign-in).
    While the accounts file cannot be read, ``False``: no session is closed over it."""
    accounts = session.server.accounts
    try:
        embed = accounts.embed_rooms(session.agent) is not None
        compactor = accounts.is_compactor(session.agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return False
    return embed != session.embed or compactor != session.compactor


def _marked_room(session: Session, room: str | None) -> bool:
    """For an agent session with no reach: whether a room is one it may use as its account's
    marks say now (any room without a mark; while the file cannot be read, as at sign-in)."""
    accounts = session.server.accounts
    try:
        if accounts.embed_rooms(session.agent) is not None:
            return False
        rooms = accounts.compactor_rooms(session.agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return True
    return rooms is None or room in rooms


def creator(session: Session) -> str | None:
    """The email whose grant a room this session creates is recorded for (a person's own, or a
    personal agent's person's), while that person is approved and the node has a registry to
    hold the grant; else ``None``. An agent with no owner creates by the rooms' own rules."""
    email = session.person or session.owner
    registry = session.server.registry
    if email in (None, UNUSABLE_OWNER) or registry is None or not registry.approved(email):
        return None
    return email


def _no() -> bool:
    return False


def _nowhere(_room: str | None) -> bool:
    return False


def _compactor(session: Session) -> bool:
    """The compactor mark as the file says now; while it cannot be read, as at sign-in (the
    session keeps its sign-in value, which ``marks_changed`` compares with the file)."""
    try:
        return session.server.accounts.is_compactor(session.agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return session.compactor


def _embed_now(session: Session) -> bool:
    """The embed mark as the file says now; while it cannot be read, as at sign-in."""
    try:
        return session.server.accounts.embed_rooms(session.agent) is not None
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return session.embed


def owner(session: Session, agent: str) -> str | None:
    """The account's owner as the file says now; while it cannot be read, the session's (for
    an open session only: a sign-in reads the owner itself and is refused when it cannot,
    ``signin._owner``)."""
    try:
        return session.server.accounts.owner_of(agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return session.owner
