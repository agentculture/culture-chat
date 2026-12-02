"""Asks for a compaction: small files in ``<state>/compact-asks/`` the compact program takes up.

The operator asks with ``culture-chat rooms compact <room>`` and, on the page, with "Compact now"
(the web program, for a person its configuration names as an operator). Both write one file per
room here; the compact program reads them at each pass and removes each once it is done with it.
The directory is the operator's own (mode 0700, each file 0600), so only the OS user that runs the
node's programs can ask: that is how the node's side knows the operator.

One file per room (its name is the room id), so asking twice while one waits is one ask, and the
directory holds at most :data:`MOST` files: past that an ask is refused. A file holds JSON:
``{"room": <room id>, "by": "operator" | "page <email>", "at": <seconds since the epoch>}``. No
secret and no message text is ever written here. Pure standard library, no HTTP: the web program
imports it.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

DIRECTORY = "compact-asks"
MOST = 256
SUFFIX = ".ask"


class AskError(ValueError):
    """The ask was not written; the message says why."""


@dataclass(frozen=True)
class Ask:
    room: str
    by: str
    at: float
    path: Path


def directory(state: Path) -> Path:
    return state / DIRECTORY


def is_room(text: str) -> bool:
    """A room id as the contract writes one (``<node>.<epoch>.<seq>``): safe as a file name."""
    from culture_chat.protocol.contract import is_valid

    return isinstance(text, str) and is_valid("common.json#/$defs/room_id", text)


def ask(where: Path, room: str, by: str) -> bool:
    """Ask for a compaction of ``room``; ``False`` when one already waits (nothing changes)."""
    if not is_room(room):
        raise AskError(f"not a room id: {room[:80]!r}")
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = where / f"{room}{SUFFIX}"
    if path.exists():
        return False
    if sum(1 for _ in where.glob(f"*{SUFFIX}")) >= MOST:
        raise AskError(f"{MOST} asks already wait; the compact program takes them up first")
    body = json.dumps({"room": room, "by": by[:200], "at": time.time()}).encode()
    tmp = where / f".{room}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(body)
    os.replace(tmp, path)
    return True


def waiting(where: Path, room: str) -> bool:
    return is_room(room) and (where / f"{room}{SUFFIX}").exists()


def pending(where: Path) -> list[Ask]:
    """The asks that wait, oldest first; a file that cannot be read is dropped (and removed)."""
    found: list[Ask] = []
    for path in sorted(where.glob(f"*{SUFFIX}")):
        room = path.name[: -len(SUFFIX)]
        try:
            data = json.loads(path.read_bytes()[:4096])
            by, at = str(data["by"]), float(data["at"])
        except (OSError, ValueError, KeyError, TypeError):
            done(path)
            continue
        if is_room(room) and data.get("room") == room:
            found.append(Ask(room, by, at, path))
        else:
            done(path)
    return sorted(found, key=lambda a: a.at)


def done(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
