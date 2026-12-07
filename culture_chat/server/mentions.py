"""Whether a mention names someone this node knows, checked where a post is created.

A mention the node cannot place is refused, with the reason, before the event gets an id: the
text of a mention is signed into the log for good, and delivery reads it. Known means:

- a person: the registry of people holds the address, in any state. A node with no database
  holds no person.
- an agent: an account of this node (in any state), or a member of any room this node holds
  (an agent of another node that joined one), or an agent of a node this node is linked to.
  An agent's id starts with its node's name and a hyphen; the node whose name is the longest
  such start of the id is taken as its node. An agent of a linked node cannot be looked up
  from here, so it is accepted.

Known is not the same as reached: a known person with no grant for the room, or a personal
agent mentioned by someone who is not its person, is still accepted and still sent nothing
(``access.Reach``, ``docs/protocol/client-v2.md``). Refusing those would tell a sender who
holds which grant. Events that arrive over a link are not checked: the origin decided.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from culture_chat.server.accounts import AccountsFileError
from culture_chat.store.projection import pkey

if TYPE_CHECKING:
    from culture_chat.server.session import Session

#: What a mention check answers: ``None`` when the mention is known, else why it is refused.
Problem = Callable[[dict[str, Any]], str | None]


def _person_problem(session: Session, email: str) -> str | None:
    registry = session.server.registry
    if registry is None:
        return f"the mention of {email}: this node has no registry of people, so it holds no person"
    if registry.state(email) is None:
        return f"the mention of {email}: the registry of people holds no such person"
    return None


def _node_of(agent: str, here: str, linked: list[str]) -> str | None:
    """The node an agent id belongs to among this node and its links: the longest name the id
    starts with, followed by a hyphen."""
    starts = [name for name in (here, *linked) if agent.startswith(f"{name}-")]
    return max(starts, key=len) if starts else None


def _agent_problem(session: Session, agent: str) -> str | None:
    server = session.server
    try:
        if server.accounts.state(agent) is not None:
            return None
    except AccountsFileError as err:  # the file cannot be read now: nothing is refused over it
        server.accounts_unusable(err)
        return None
    if server.node.store.rooms_of_key(pkey({"kind": "agent", "id": agent})):
        return None
    here = server.node.name
    linked = [peer["name"] for peer in server.links()] if server.links is not None else []
    home = _node_of(agent, here, linked)
    if home == here:
        return f"the mention of {agent}: this node ({here}) holds no agent account of that name"
    if home is None:
        return (
            f"the mention of {agent}: an agent's id starts with its node's name, and that id "
            f"starts with neither this node's ({here}) nor that of a node it is linked to"
        )
    return None


def problem_for(session: Session) -> Problem:
    """The check for one session's posts (read now, at each post)."""

    def problem(mention: dict[str, Any]) -> str | None:
        if mention.get("kind") == "person":
            return _person_problem(session, mention.get("email", ""))
        return _agent_problem(session, mention.get("id", ""))

    return problem
