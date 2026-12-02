"""The ``hello`` of a client session: client protocol 1 or 2, an agent or a person.

Protocol 1 is answered exactly as culture-chat 0.12 answered it. At protocol 2 the welcome
carries ``protocol``, and an account with the ``web`` mark may open the session for a person
(``docs/protocol/client-v2.md``): the person must be listed approved in the node's copy of
the registry, after a read of Postgres that started when the hello arrived. That read runs in
the registry's own thread, never on the loop and never in the executor that checks agents'
secrets, so a slow or absent Postgres delays and refuses only people.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from culture_chat.protocol.contract import problems
from culture_chat.server import access
from culture_chat.server.accounts import UNUSABLE_OWNER, AccountsFileError

if TYPE_CHECKING:
    from culture_chat.server.session import Session

HELLO_TIMEOUT = 5.0
#: The client protocols this node speaks; the link protocol is separate and stays 1.
CLIENT_PROTOCOLS = (1, 2)

NO_DATABASE = (
    "this node has no database configured (CULTURE_CHAT_PG_DSN is not set), so it cannot "
    "check a person against the registry and opens no session for a person"
)
NO_REGISTRY = "the node cannot read the registry of people now; try again later"
NO_ACCOUNTS = "the node cannot check accounts now; try again later"


class Refused(Exception):
    """The hello is refused: the error ``code``, the ``detail`` for the client, the log line."""

    def __init__(self, code: str, detail: str, why: str):
        super().__init__(why)
        self.code, self.detail, self.why = code, detail, why


async def sign_in(session: Session) -> bool:
    """Read and answer the hello; ``True`` when the session is open."""
    try:
        hello = await asyncio.wait_for(session.read(), HELLO_TIMEOUT)
    except TimeoutError:
        session.error("unauthenticated", "no hello within 5 seconds")
        session.end("no hello within 5 seconds")
        return False
    try:
        protocol = _protocol(hello)
        agent = await _account(session, hello)
        person = hello.get("person")
        owner = _owner(session, agent) if person is None else None
        if person is not None:
            await _person(session, agent, person)
    except Refused as refused:
        session.error(refused.code, refused.detail)
        session.end(refused.why)
        return False
    session.agent, session.protocol = agent, protocol
    if person is None:
        session.participant = {"kind": "agent", "id": agent}
        session.owner = owner
        session.compactor = _compactor(session, agent)
        rooms = _embed(session, agent)
        session.embed, session.embed_rooms = rooms is not None, rooms or frozenset()
    else:
        email = person["email"].lower()
        session.participant = {"kind": "person", "email": email}
        session.proof = person["proof"]
        guests = session.server.guests
        session.guest = guests is not None and email in guests.people
    session.reach = access.reach(session)
    welcome: dict[str, Any] = {"frame": "welcome"}
    if protocol >= 2:
        welcome["protocol"] = protocol
    welcome.update(
        node=session.node.name,
        epoch=session.node.epoch,
        participant=session.participant,
        head=session.store.last_position(),
    )
    session.write(welcome)
    return True


def _protocol(hello: dict[str, Any]) -> int:
    if hello.get("frame") == "hello" and hello.get("protocol") not in CLIENT_PROTOCOLS:
        raise Refused(
            "unsupported_version",
            "this node speaks client protocol 1 and 2",
            "protocol error: unsupported_version",
        )
    wrong = problems("client.json#/$defs/hello", hello)
    if wrong:
        raise Refused(
            "invalid",
            "the first frame must be a valid hello: " + wrong[0],
            "protocol error: the first frame was not a valid hello",
        )
    return hello["protocol"]


async def _account(session: Session, hello: dict[str, Any]) -> str:
    """The signed-in account's mesh id, once its secret and state are checked."""
    agent, node = hello["as"]["id"], session.node.name
    if agent.split("-", 1)[0] != node:
        raise Refused(
            "unauthenticated",
            f"this node speaks only for agents of {node}",
            f"unauthenticated: {agent} is not an agent of {node}",
        )
    loop = asyncio.get_running_loop()
    accounts = session.server.accounts
    try:
        state = await loop.run_in_executor(None, accounts.verify, agent, hello["credential"])
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        raise Refused(
            "unauthenticated",
            NO_ACCOUNTS,
            f"unauthenticated: the accounts file is not usable, {agent} not checked",
        ) from None
    if state is None:
        raise Refused(
            "unauthenticated",
            "unknown agent or wrong credential",
            f"unauthenticated: unknown agent or wrong credential for {agent}",
        )
    if state != "active":
        raise Refused(
            "suspended", f"the account is {state}", f"suspended: the account of {agent} is {state}"
        )
    return agent


def _owner(session: Session, agent: str) -> str | None:
    """The account's owner, read now; a sign-in is refused when it cannot be read (the file
    became unusable after ``verify``) or names no one, never opened as an agent with no owner."""
    try:
        owner = session.server.accounts.owner_of(agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        raise Refused(
            "unauthenticated",
            NO_ACCOUNTS,
            f"unauthenticated: the accounts file is not usable, the owner of {agent} not read",
        ) from None
    if owner == UNUSABLE_OWNER:
        raise Refused(
            "not_permitted",
            "the account's owner mark is not a valid email; an operator sets it again",
            f"not_permitted: the owner mark of {agent} is not a lowercase email",
        )
    return owner


async def _person(session: Session, agent: str, person: dict[str, Any]) -> None:
    """Refuse unless ``agent`` carries the web mark and the registry approves the person."""
    server, email = session.server, person["email"].lower()
    try:
        web = server.accounts.is_web(agent)
    except AccountsFileError as err:
        server.accounts_unusable(err)
        web = False
    if not web:
        raise Refused(
            "not_permitted",
            "only an account with the web mark opens a session for a person",
            f"not_permitted: {agent} has no web mark and named {email}",
        )
    registry = server.registry
    if registry is None:
        raise Refused("unauthenticated", NO_DATABASE, f"unauthenticated: {email}, no database")
    if not await registry.check():
        raise Refused(
            "unauthenticated", NO_REGISTRY, f"unauthenticated: {email}, registry not readable"
        )
    state = registry.state(email)
    if state is None:
        raise Refused(
            "unauthenticated",
            f"the registry lists no person {email}",
            f"unauthenticated: {email} is not in the registry",
        )
    if not registry.approved(email):
        raise Refused(
            "suspended", f"the person is {state}", f"suspended: {email} is {state}, not approved"
        )


def _compactor(session: Session, agent: str) -> bool:
    try:
        return session.server.accounts.is_compactor(agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return True  # unknown: the account may send only what a compactor may, until read


def _embed(session: Session, agent: str) -> frozenset[str] | None:
    """The rooms the account's embed mark names, ``None`` without the mark."""
    try:
        return session.server.accounts.embed_rooms(agent)
    except AccountsFileError as err:
        session.server.accounts_unusable(err)
        return frozenset()  # unknown: read as the mark naming no room, so it sends nothing
