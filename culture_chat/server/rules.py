"""The origin's rule table: who may ask for each event type and send each client frame.

These run where an event is *created*, before an id is drawn. They read only
the store's current state, never the network, so the link task can reuse the
store-and-deliver step (:meth:`Node.commit`) without these origin-only checks.
Each refusal carries a client error code from ``contract/client.json``.

Every event type and every client frame of the contract has an entry here
(:data:`EVENT_RULES`, :data:`CLIENT_FRAMES`); one without an entry is refused, never
allowed, and ``tests/test_rule_table.py`` reads the contract and fails on a missing entry.
Who asks is an :class:`Asker`: an agent, a person, a personal agent (an agent account with
an owner, which uses its person's grants) or a guest (off in this delivery). The four
access rules are written out in ``docs/protocol/client-v2.md``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple

from culture_chat.server.compaction_checks import bounds_problem, overlap
from culture_chat.store import Store


class Refusal(Exception):
    """A refused request: ``code`` is a ``client.json`` error code, ``detail`` says why."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail[:300]


def _room(store: Store, room_id: str | None) -> dict[str, Any]:
    room = store.room(room_id) if room_id else None
    if room is None:
        raise Refusal("unknown_room", f"this node holds no room {room_id}")
    return room


#: Said when a grant at level ``read`` is used to send (the asker already sees the room).
READ_ONLY = "this grant is read-only: the room may be read, not written to"


def _need_write(asker: Asker, room_id: str | None) -> None:
    if asker.may_send is not None and not asker.may_send(room_id):
        raise Refusal("not_permitted", READ_ONLY)


def _scope_has_home(scope: dict[str, Any], home: str) -> None:
    if scope.get("mode") == "listed" and home not in scope.get("nodes", []):
        raise Refusal("invalid", f"a listed scope must include the room's home node {home}")


def _message_in(store: Store, event_id: str, room_id: str, what: str) -> dict[str, Any]:
    held = store.get(event_id)
    if held is None or held.event["type"] != "message.post" or held.event.get("room") != room_id:
        raise Refusal("invalid", f"{what} {event_id} is not a message of this room")
    return held.event


def _owner_at_home(node: str, room: dict[str, Any], sender: dict) -> None:
    if room["home"] != node:
        raise Refusal("not_permitted", f"only the room's home node {room['home']} may change it")
    if room["owner"] != sender:
        raise Refusal("not_permitted", "only the room's owner may change it")


#: The kinds of session (:attr:`Asker.role`).
AGENT, PERSON, PERSONAL, GUEST = "agent", "person", "personal", "guest"
_ANYONE = frozenset({AGENT, PERSON, PERSONAL, GUEST})
_GRANTED = frozenset({AGENT, PERSON, PERSONAL})
_AGENT = frozenset({AGENT})
#: What an account with the compactor mark may send besides a compaction: its membership.
COMPACTOR_TYPES = frozenset({"room.compaction", "member.join", "member.leave"})


def _no() -> bool:
    return False


@dataclass(frozen=True)
class Asker:
    """Who asks for an event, as the rules read it.

    ``may_use`` says whether a person, personal agent or guest may use a room now (its
    grants, or the sandbox); ``None`` for an agent, which every room's own rules decide.
    ``is_bridge`` and ``is_compactor`` read the account's marks when a rule needs them.
    """

    participant: dict[str, Any]
    role: str = AGENT
    may_use: Callable[[str | None], bool] | None = None
    is_bridge: Callable[[], bool] = _no
    is_compactor: Callable[[], bool] = _no
    #: Whether a person or personal agent may create a room now: its person is approved and the
    #: node has a registry to hold the grant (an agent with no owner needs neither).
    may_create: Callable[[], bool] = _no
    #: Whether a person, personal agent or guest may send into a room now: its grant is at level
    #: ``write`` (``access.Reach.send_ok``, the one rule); ``None`` for an agent.
    may_send: Callable[[str | None], bool] | None = None
    #: The embed mark, read now: such an account sends no event (``EMBED_FRAMES``), also when the
    #: mark was set after its session opened.
    is_embed: Callable[[], bool] = _no
    #: Why a mention in a room is refused, or ``None`` when the post can be for them
    #: (``mentions.problem_for``); ``None`` here checks nothing (a rule test without a server).
    mention_problem: Callable[[dict[str, Any], str], str | None] | None = None


def check(
    store: Store,
    node: str,
    asker: Asker,
    etype: str,
    room_id: str | None,
    data: dict[str, Any],
) -> None:
    """Raise :class:`Refusal` unless ``asker`` may create this event through this node.

    The order: the rule entry, the kind of session, the account's marks, the room's
    grant (before the room is looked up, so a refusal never tells whether a room exists),
    the room and its scope, then the type's own check.
    """
    rule = EVENT_RULES.get(etype)
    if rule is None:
        raise Refusal("not_permitted", f"no rule of this node allows {etype}")
    if asker.role not in rule.roles:
        raise Refusal("not_permitted", f"a {_NAMES[asker.role]} may not send {etype}")
    if asker.role == AGENT and asker.is_embed():
        raise Refusal("not_permitted", "an embed account sends no event")
    if asker.role == AGENT and etype not in COMPACTOR_TYPES and asker.is_compactor():
        raise Refusal("not_permitted", "a compactor account sends only room.compaction")
    if rule.mark == "bridge" and not asker.is_bridge():
        raise Refusal("not_permitted", f"only a bridge identity of this node sends {etype}")
    if rule.mark == "compactor" and not asker.is_compactor():
        raise Refusal("not_permitted", f"only an account with the compactor mark sends {etype}")
    if not rule.room:
        rule.check(_Ask(store, node, asker, {}, data))
        return
    if asker.may_use is not None and not asker.may_use(room_id):
        raise Refusal("not_permitted", "this session may not use that room")
    if rule.write:  # the room is one the asker may see, so saying why leaks nothing
        _need_write(asker, room_id)
    room = _room(store, room_id)
    _in_scope(node, room)
    rule.check(_Ask(store, node, asker, room, data))


_NAMES = {AGENT: "agent", PERSON: "person", PERSONAL: "personal agent", GUEST: "guest"}


class _Ask(NamedTuple):
    """One request for an event, as the per-type rules read it (``room`` empty if none)."""

    store: Store
    node: str
    asker: Asker
    room: dict[str, Any]
    data: dict[str, Any]

    @property
    def sender(self) -> dict[str, Any]:
        return self.asker.participant


def _in_scope(node: str, room: dict[str, Any]) -> None:
    """A node creates no event of a room whose scope does not include it (Containment)."""
    scope = room.get("scope") or {}
    if scope.get("mode") == "listed" and node not in scope.get("nodes", []):
        raise Refusal("not_permitted", f"this node {node} is outside the room's scope")


def _not_archived(room: dict[str, Any]) -> None:
    if room.get("archived") is True:
        raise Refusal("not_permitted", "the room is archived")


def _check_update(ask: _Ask) -> None:
    _owner_at_home(ask.node, ask.room, ask.sender)


def _check_scope(ask: _Ask) -> None:
    _owner_at_home(ask.node, ask.room, ask.sender)
    _scope_has_home(ask.data["scope"], ask.room["home"])


def _check_join(ask: _Ask) -> None:
    _not_archived(ask.room)


def _check_leave(ask: _Ask) -> None:
    if ask.data["participant"] == ask.sender:
        return  # leaving is stopping to follow, which a reader may do
    if ask.room["owner"] != ask.sender:
        raise Refusal("not_permitted", "only the participant or the room's owner removes it")
    _need_write(ask.asker, ask.room["id"])  # removing another is a change to the room


def _check_close(ask: _Ask) -> None:
    root = _message_in(ask.store, ask.data["thread"], ask.room["id"], "thread")
    if root["sender"] != ask.sender and ask.room["owner"] != ask.sender:
        raise Refusal("not_permitted", "only the root's sender or the room's owner closes it")
    _thread_open(ask.store, ask.data["thread"], "the thread is already closed")


def _thread_open(store: Store, thread_id: str, why: str = "the thread is closed") -> None:
    thread = store.thread(thread_id)
    if thread and thread.get("closed_event"):
        raise Refusal("thread_closed", why)


def _check_create(ask: _Ask) -> None:
    if ask.asker.role != AGENT and not ask.asker.may_create():
        raise Refusal("not_permitted", "this session may not create a room now")
    _scope_has_home(ask.data["scope"], ask.node)
    if ask.store.room_by_name(ask.data["name"]) is not None:
        raise Refusal("invalid", f"this node already holds a room named {ask.data['name']}")


def _check_presence(ask: _Ask) -> None:
    if ask.data["participant"] != ask.sender:
        raise Refusal("not_permitted", "a participant sets only its own presence")


def _check_node_start(ask: _Ask) -> None:  # no session reaches it (its roles are empty)
    raise Refusal("not_permitted", "only the node itself creates node.start")


def _member_of_open_room(ask: _Ask) -> None:
    _not_archived(ask.room)
    if not ask.store.is_member(ask.room["id"], ask.sender):
        raise Refusal("not_member", "join the room before sending in it")


def _check_notice(ask: _Ask) -> None:
    _member_of_open_room(ask)
    _message_in(ask.store, ask.data["thread"], ask.room["id"], "thread")
    _message_in(ask.store, ask.data["reply_to"], ask.room["id"], "reply_to")
    _thread_open(ask.store, ask.data["thread"])


def _check_compaction(ask: _Ask) -> None:
    """The home node, membership, the thread, the stretch's bounds (messages of the room, not
    thread replies for a room's compaction, ``first`` no later than ``last``) and no overlap
    with a compaction it holds (``compaction_checks``)."""
    if ask.room["home"] != ask.node:
        raise Refusal("not_permitted", f"only the room's home node {ask.room['home']} compacts it")
    _member_of_open_room(ask)
    if "thread" in ask.data:
        _message_in(ask.store, ask.data["thread"], ask.room["id"], "thread")
    wrong = bounds_problem(ask.store, ask.room["id"], ask.data, held=True)
    if wrong:
        raise Refusal("invalid", wrong)
    other = overlap(ask.store, ask.room["id"], ask.data)
    if other:
        raise Refusal("invalid", f"the stretch overlaps the compaction {other}")


def _check_post(ask: _Ask) -> None:
    store, room, data = ask.store, ask.room, ask.data
    if "run" in data and not ask.asker.is_bridge():
        raise Refusal("not_permitted", "only a bridge identity of this node may post run output")
    _not_archived(room)
    if not store.is_member(room["id"], ask.sender):
        raise Refusal("not_member", "join the room before posting")
    if "reply_to" in data:
        _message_in(store, data["reply_to"], room["id"], "reply_to")
    if "thread" in data:
        _message_in(store, data["thread"], room["id"], "thread")
        _thread_open(store, data["thread"])
    for mention in data.get("mentions", []) if ask.asker.mention_problem else []:
        wrong = ask.asker.mention_problem(mention, room["id"])
        if wrong:
            raise Refusal("invalid", wrong)


class Rule(NamedTuple):
    """Who may ask for one event type through a client session, and its own check."""

    roles: frozenset[str]  # the kinds of session that may ask for it at all
    room: bool  # whether it names a room (then the grant, the room and its scope are checked)
    check: Callable[[_Ask], None]
    mark: str | None = None  # an account mark the sender must carry: bridge or compactor
    #: Whether a grant at level ``read`` is refused it: every type but the two that are only
    #: membership (``member.join``, and ``member.leave``, which checks its own).
    write: bool = True


#: Every event type of the contract. A type with no entry is refused (``check``).
EVENT_RULES: dict[str, Rule] = {
    "node.start": Rule(frozenset(), False, _check_node_start),
    "room.create": Rule(_GRANTED, False, _check_create),
    "room.update": Rule(_GRANTED, True, _check_update),
    "room.scope": Rule(_GRANTED, True, _check_scope),
    "member.join": Rule(_ANYONE, True, _check_join, write=False),
    "member.leave": Rule(_ANYONE, True, _check_leave, write=False),
    "message.post": Rule(_ANYONE, True, _check_post),
    "thread.close": Rule(_GRANTED, True, _check_close),
    "presence.update": Rule(_ANYONE, False, _check_presence),
    "run.notice": Rule(_AGENT, True, _check_notice, "bridge"),
    "room.compaction": Rule(_AGENT, True, _check_compaction, "compactor"),
}

#: The event types a guest may ask for (rule 1: an allow-list).
GUEST_TYPES = frozenset(t for t, rule in EVENT_RULES.items() if GUEST in rule.roles)


class FrameRule(NamedTuple):
    """Who sends one client frame, and whether a guest may."""

    sender: str  # "client" or "node"
    after_hello: bool  # a client sends it once signed in (``hello`` is the first frame only)
    guest: bool  # a guest's session may send it (rule 1: an allow-list of frames)
    protocol: int = 1  # the client protocol that added it: a lower session refuses it (invalid)
    roles: frozenset[str] = _ANYONE  # the kinds of session that may send it (else not_permitted)


#: Every frame of ``contract/client.json``. A frame with no entry, or one only a node
#: sends, is refused from a client (``invalid``); one a guest may not send, ``not_permitted``.
CLIENT_FRAMES: dict[str, FrameRule] = {
    "hello": FrameRule("client", False, True),
    "send": FrameRule("client", True, True),
    "subscribe": FrameRule("client", True, True),
    "ping": FrameRule("client", True, True),
    "welcome": FrameRule("node", False, False),
    "sent": FrameRule("node", False, False),
    "event": FrameRule("node", False, False),
    "caught_up": FrameRule("node", False, False),
    "error": FrameRule("node", False, False),
    "pong": FrameRule("node", False, False),
    # The query frames (client protocol 2, design record Decision 5). A guest sends none: its
    # allow-list (rule 1, the owner's answer 9) is send, subscribe and ping, and widening it
    # is the owner's to decide (guests are off until D6). Each request is answered from the
    # same access functions delivery uses; ``peers`` is for an agent with no owner only.
    "rooms": FrameRule("client", True, False, 2),
    "members": FrameRule("client", True, False, 2),
    "threads": FrameRule("client", True, False, 2),
    "presence": FrameRule("client", True, False, 2),
    "peers": FrameRule("client", True, False, 2, _AGENT),
    "rooms_page": FrameRule("node", False, False, 2),
    "members_page": FrameRule("node", False, False, 2),
    "threads_page": FrameRule("node", False, False, 2),
    "presence_page": FrameRule("node", False, False, 2),
    "peers_page": FrameRule("node", False, False, 2),
}

#: The query frames a client may send at protocol 2 (``Session.HANDLERS`` answers each).
QUERY_FRAMES = ("rooms", "members", "threads", "presence", "peers")

#: The row of the ``embed`` mark (the embed program's account): the only frames it may send
#: after its hello. It reads the rooms its mark names and sends no event at all (no ``send``),
#: and asks no query but ``rooms`` (``Session.handle`` refuses the rest, ``not_permitted``).
EMBED_FRAMES = frozenset({"subscribe", "ping", "rooms"})

#: The frames a guest may send after its hello.
GUEST_FRAMES = frozenset(f for f, rule in CLIENT_FRAMES.items() if rule.after_hello and rule.guest)
