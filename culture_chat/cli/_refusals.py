"""The hint under a node's refusal: true for the verb that was refused, and naming the argument.

The node's own detail states the rule that refused (it is printed in the error's message);
the hint never states a rule that may not apply to the verb. For ``invalid`` the node names
the field of its frame that was wrong (``maxLength at ['text']: ...``, or ``thread <id> is
not a message of this room``), and the hint names the command-line argument that set it and
what it takes.
"""

from __future__ import annotations

import argparse
import re

#: What a room id is, wherever a caller meets both room ids and message ids.
ROOM_ID = (
    "a room id, as 'rooms create' or the first column of 'rooms list' printed it (a room id "
    "and a message id have the same shape, <node>.<epoch>.<n>: a room id is the id of the "
    "room's room.create event)"
)
#: The same, for an ``explain`` entry.
IDS = """\
A room id and an event id have the same shape, `<node>.<epoch>.<n>`: the room id is the id of
the room's `room.create` event, as `rooms create` printed it and the first column of `rooms
list` shows it; a message's id is the one `messages post` printed. One passed where the other
is wanted is refused (`invalid`, or `unknown_room`).
"""
#: How long a message's text may be (``message.post.json``).
TEXT_LIMIT = "1 to 16,000 characters (characters, not bytes)"
_MESSAGE_ID = "the id of a message of that room, as 'messages post' printed it (not a room id)"

#: A field of the node's frame -> (the argument that sets it, what that argument takes).
_ARGUMENTS = {
    "room": ("<room>", ROOM_ID),
    "rooms": ("--room", ROOM_ID),
    "text": ("<text>", TEXT_LIMIT),
    "thread": ("--thread", _MESSAGE_ID),
    "reply_to": ("--reply-to", _MESSAGE_ID),
    "mentions": (
        "--mention",
        "the mesh id of an agent (thor-bob: an account of this node, an agent of a node it "
        "trusts, or a member of the room) or the email of a person who holds a grant for the "
        "room",
    ),
    "participant": ("--participant", "a member's mesh id (thor-bob) or email"),
    "name": (
        "<name>",
        "1 to 64 of a-z, 0-9, '.', '_' and '-', starting with a letter or a digit",
    ),
    "title": ("--title", "1 to 200 characters"),
    "topic": ("--topic", "at most 1,000 characters"),
    "reason": ("--reason", "at most 300 characters"),
    "status": ("--status", "at most 200 characters"),
}

#: Where a verb sets a field with a positional argument rather than the flag above.
_POSITIONAL = {
    ("messages", "close-thread"): {"thread": "<thread>"},
    ("rooms", "history"): {"rooms": "<room>"},
}

#: Who may do what a verb asks, where one rule names it (the node's detail says which refused).
_WHO_MAY = {
    ("messages", "close-thread"): "a thread is closed by its root's sender or the room's owner",
    ("rooms", "leave"): (
        "anyone leaves by themselves; only the room's owner removes another member "
        "(--participant)"
    ),
    ("messages", "post"): (
        "a member posts into a room it may send into (a grant at level read may not)"
    ),
}

_REMEDIES = {
    "unauthenticated": "check --as / CULTURE_CHAT_AGENT and the secret 'accounts add' printed",
    "suspended": "ask the node's operator to reactivate the account",
    "unknown_room": f"pass {ROOM_ID}",
    "not_member": "join first: culture-chat rooms join <room>",
    "thread_closed": "post outside the thread, or open a new one",
    "too_large": "send a shorter text",
}

_FIELD = re.compile(r"\bat \['([a-z_]+)'|^([a-z_]+) \S+ is not a message of this room")
#: The node's refusal of a mention it cannot place (``server/mentions.py``).
_MENTION = "the mention of "
#: Under a verb, a code's hint when the general one would be false.
_BY_VERB = {
    ("messages", "close-thread", "thread_closed"): (
        "nothing to do: the thread is closed already (a thread is not opened again)"
    ),
}


def verb_path(args: argparse.Namespace) -> tuple[str, ...]:
    """The noun and verb that ``args`` came from (``("messages", "post")``), as far as known."""
    command = getattr(args, "command", None)
    if not command:
        return ()
    sub = getattr(args, f"{command}_command", None)
    return (command, sub) if sub else (command,)


def _argument(path: tuple[str, ...], detail: str) -> str:
    found = _FIELD.search(detail)
    field = (found.group(1) or found.group(2)) if found else ""
    if detail.startswith(_MENTION):
        field = "mentions"
    if field not in _ARGUMENTS:
        return ""
    flag, takes = _ARGUMENTS[field]
    flag = _POSITIONAL.get(path, {}).get(field, flag)
    return f"the argument {flag} was refused: it takes {takes}"


def remedy(code: str, detail: str, path: tuple[str, ...]) -> str:
    """The hint for a refusal ``code`` with the node's ``detail``, for the verb at ``path``."""
    explain = f"see: culture-chat explain {' '.join(path) or '<noun> <verb>'}"
    if code == "invalid":
        return _argument(path, detail) or explain
    if code == "not_permitted":
        said = "the node's detail says what refused it"
        rule = None if "archived" in detail else _WHO_MAY.get(path)
        return f"{rule}; {said}" if rule else f"{said}; {explain}"
    return _BY_VERB.get((*path, code)) or _REMEDIES.get(code, explain)
