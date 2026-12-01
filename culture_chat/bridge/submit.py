"""Submit a run for an agent, with its conversation as the caller reference.

The record written here is what the serving bridge acts on: a run it did not
submit, or one submitted without a conversation, has no record and posts
nowhere. The token the core returns is stored and never shown.

Only an agent id may own a run: chat protocol v1 lets any trusted linked node
speak for a person, so a person owner waits for person sign-in in part two
(planned). A replayed submit (the same idempotency key, for example a retry
after a lost answer) carries no token: the bridge keeps the one it stored, and
when it stored none it cannot pass replies to the run and says so.
"""

from __future__ import annotations

import secrets
from typing import Any

from culture_chat.bridge import contract
from culture_chat.bridge.core import CoreClient, CoreError
from culture_chat.bridge.store import BridgeStore
from culture_chat.client import as_participant
from culture_chat.protocol.contract import problems as chat_problems

SCHEME = "culture-chat"
ATTEMPTS = 3


PERSON_OWNERS = (
    "only an agent id may own a run: chat protocol v1 lets any trusted linked node speak "
    "for a person, so person owners wait for person sign-in in part two (planned)"
)


class SubmitError(ValueError):
    """The submit is refused before anything is sent to the core."""


class UnsavedRun(Exception):
    """The core accepted the run, but the bridge could not save its token or record."""

    def __init__(self, run_id: str, token_saved: bool, err: OSError):
        what = "record" if token_saved else "token"
        super().__init__(f"the core accepted run {run_id} but its {what} was not saved: {err}")
        self.run_id, self.token_saved = run_id, token_saved


def caller_ref(owner: str, room: str | None, thread: str | None) -> dict[str, Any] | None:
    """``{scheme, values}`` naming the room, the thread and the identity that may answer."""
    if room is None:
        if thread is not None:
            raise SubmitError("a thread needs its room")
        return None
    values = {"room": room, "participant": owner}
    if thread is not None:
        values["thread"] = thread
    ref = {"scheme": SCHEME, "values": values}
    wrong = contract.problems("caller_ref", ref)
    if wrong:
        raise SubmitError(f"the conversation cannot be a caller reference: {wrong[0]}")
    return ref


def principal(owner: str) -> dict[str, str]:
    """Who asked, as the control API records it: the owning agent."""
    return {"kind": "agent", "id": owner}


def is_agent_id(owner: Any) -> bool:
    """Whether ``owner`` is a chat agent id (the only owner the bridge accepts or answers)."""
    if not isinstance(owner, str) or "@" in owner:
        return False
    return not chat_problems("common.json#/$defs/participant", as_participant(owner))


def submit(
    core: CoreClient,
    store: BridgeStore,
    *,
    owner: str,
    agent_id: str,
    harness: str,
    repo: str,
    task: str,
    room: str | None = None,
    thread: str | None = None,
    deadline: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Submit; store the token and the record.

    Returns ``{"run", "replayed", "token_held"}`` (never the token). Raises
    :class:`UnsavedRun` when the core took the run but saving failed.
    """
    if "@" in owner:
        raise SubmitError(PERSON_OWNERS)
    if not is_agent_id(owner):
        raise SubmitError(f"{owner!r} is not a chat agent id")
    ref = caller_ref(owner, room, thread)
    node = core.node
    if agent_id.split("-", 1)[0] != node:
        raise SubmitError(f"the bridge serves runs on its own host ({node}) only, not {agent_id}")
    body: dict[str, Any] = {
        "agent_id": agent_id,
        "harness": harness,
        "repo": repo,
        "task": task,
        "caller": principal(owner),
        "idempotency_key": idempotency_key or "chat-submit-" + secrets.token_hex(16),
    }
    if ref is not None:
        body["caller_ref"] = ref
    if deadline is not None:
        body["deadline"] = deadline
    sent = _submit_keyed(core, body)
    run = sent["run"]
    replayed = sent.get("replayed") is True
    token_saved = False
    try:
        if "run_token" in sent:  # a new run; a replay carries none and keeps the stored one
            store.save_token(run["id"], sent["run_token"])
            token_saved = True
        else:
            token_saved = store.token(run["id"]) is not None
        if store.record(run["id"]) is None:
            record = new_record(run["id"], owner, room, thread, ref)
            if run.get("trace"):
                record["trace"] = run["trace"]
            store.save_record(record)
    except OSError as err:
        raise UnsavedRun(run["id"], token_saved, err) from None
    return {"run": run, "replayed": replayed, "token_held": token_saved}


def _submit_keyed(core: CoreClient, body: dict[str, Any]) -> dict[str, Any]:
    """Retry an unanswered submit with the same key: the core takes it once."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return core.submit(body)
        except CoreError as err:
            if err.code != "unavailable" or attempt == ATTEMPTS:
                raise
    raise AssertionError("unreachable")  # pragma: no cover


def new_record(
    run_id: str, owner: str, room: str | None, thread: str | None, ref: dict | None
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "owner": owner,
        "room": room,
        "thread": thread,
        "root": thread,
        "caller_ref": ref,
        "cursor": 0,
        "questions": {},
        "pending": [],
        "output": "",
        "state": "queued",
        "done": False,
        "skip": None,
    }
