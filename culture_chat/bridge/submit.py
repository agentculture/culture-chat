"""Submit a run for a chat identity, with its conversation as the caller reference.

The record written here is what the serving bridge acts on: a run it did not
submit, or one submitted without a conversation, has no record and posts
nowhere. The token the core returns is stored and never shown.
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


class SubmitError(ValueError):
    """The submit is refused before anything is sent to the core."""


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


def principal(owner: str, bridge_id: str) -> dict[str, str]:
    """Who asked, as the control API records it: the agent itself, else the bridge as operator."""
    if "@" not in owner:
        return {"kind": "agent", "id": owner}
    return {"kind": "operator", "id": bridge_id}


def submit(
    core: CoreClient,
    store: BridgeStore,
    *,
    owner: str,
    bridge_id: str,
    agent_id: str,
    harness: str,
    repo: str,
    task: str,
    room: str | None = None,
    thread: str | None = None,
    deadline: str | None = None,
) -> dict[str, Any]:
    """Submit; store the token and the record; return the run (never the token)."""
    owner = owner.lower() if "@" in owner else owner
    if chat_problems("common.json#/$defs/participant", as_participant(owner)):
        raise SubmitError(f"{owner!r} is not a chat identity (a mesh id or an email)")
    ref = caller_ref(owner, room, thread)
    node = core.node
    if agent_id.split("-", 1)[0] != node:
        raise SubmitError(f"the bridge serves runs on its own host ({node}) only, not {agent_id}")
    body: dict[str, Any] = {
        "agent_id": agent_id,
        "harness": harness,
        "repo": repo,
        "task": task,
        "caller": principal(owner, bridge_id),
        "idempotency_key": "chat-submit-" + secrets.token_hex(16),
    }
    if ref is not None:
        body["caller_ref"] = ref
    if deadline is not None:
        body["deadline"] = deadline
    sent = _submit_keyed(core, body)
    run = sent["run"]
    store.save_token(run["id"], sent["run_token"])
    record = new_record(run["id"], owner, room, thread, ref)
    if run.get("trace"):
        record["trace"] = run["trace"]
    store.save_record(record)
    return run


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
