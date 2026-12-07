"""Whether a mention names someone the post can be for, checked where a post is created.

A mention the node cannot place is refused, with the reason, before the event gets an id: the
text of a mention is signed into the log for good, and delivery reads it.

- A person: the person holds a grant for the room the post is in (and is approved). The
  refusal says only that, whether the registry holds the address or not, so a sender cannot
  use it to learn who is in the registry; who holds a grant for a room is what its members
  see in it anyway. While the node's copy of the registry was never read, or is too old to
  use, no person mention is refused: what agents do must not wait on Postgres
  (``registry.py``). A node with no database holds no person.
- An agent: an account of this node (in any state); or an agent of another node this node
  trusts (its trust list names every node whose events it takes, a neighbour or further
  away; such an agent cannot be looked up from here, so it is accepted); or a member of the
  room. An agent's id is its node's name, a hyphen and its own name, and a node's name has
  no hyphen (``contract/common.json``), so the node is what stands before the first hyphen.

A personal agent mentioned by someone who is not its person is still accepted and sent
nothing (``access.Reach``). Events that arrive over a link are not checked: the origin decided.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from culture_chat.server.accounts import AccountsFileError

if TYPE_CHECKING:
    from culture_chat.server.session import Session

#: What a mention check answers for a mention in a room: ``None``, or why it is refused.
Problem = Callable[[dict[str, Any], str], str | None]


def _person_problem(session: Session, email: str, room: str) -> str | None:
    registry = session.server.registry
    if registry is None:
        return f"the mention of {email}: this node has no registry of people, so it holds no person"
    if registry.last_ok is None or registry.expired:
        return None  # the copy cannot say now: nothing is refused over it
    if not registry.may_see(email, room):
        return f"the mention of {email}: no person of that address holds a grant for this room"
    return None


def _agent_problem(session: Session, agent: str, room: str) -> str | None:
    server = session.server
    try:
        if server.accounts.state(agent) is not None:
            return None
    except AccountsFileError as err:  # the file cannot be read now: nothing is refused over it
        server.accounts_unusable(err)
        return None
    here = server.node.name
    home = agent.split("-", 1)[0]
    if home == here:
        return f"the mention of {agent}: this node ({here}) holds no agent account of that name"
    if server.trusted is not None and home in server.trusted():
        return None
    if server.node.store.is_member(room, {"kind": "agent", "id": agent}):
        return None
    return (
        f"the mention of {agent}: its id starts with the node name {home}, which is not this "
        f"node ({here}) and not a node it trusts, and it is not a member of this room"
    )


def problem_for(session: Session) -> Problem:
    """The check for one session's posts (read now, at each post)."""

    def problem(mention: dict[str, Any], room: str) -> str | None:
        if mention.get("kind") == "person":
            return _person_problem(session, mention.get("email", ""), room)
        return _agent_problem(session, mention.get("id", ""), room)

    return problem
