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

The directory must be a real directory of this OS user with mode 0700 (else nothing is asked or
read). The bound holds with several writers at once (a lock file, ``.lock``). An ask file is
opened without following a link and without blocking, read only if it is a regular file of this
user, and at most :data:`CAP` bytes of it; anything else named ``*.ask`` (a link, a FIFO, a
directory) is skipped and logged once. A temporary file a failed write left behind is removed
after :data:`STALE_S` seconds.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

DIRECTORY = "compact-asks"
MOST = 256
SUFFIX = ".ask"
#: The most bytes of an ask read; a longer file is not an ask.
CAP = 4096
LOCK = ".lock"
TMP = ".tmp"
#: A temporary file older than this (seconds) was left by a write that failed: removed.
STALE_S = 60.0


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


def check_directory(where: Path) -> str | None:
    """What is wrong with the spool directory, or ``None``: it must be a real directory (not a
    link), of this OS user, that no other user may read or write (mode 0700)."""
    try:
        found = os.lstat(where)
    except OSError as err:
        return f"{where} cannot be read: {err.strerror or type(err).__name__}"
    if not stat.S_ISDIR(found.st_mode):
        return f"{where} is not a directory"
    if found.st_uid != os.getuid():
        return f"{where} belongs to another user"
    if stat.S_IMODE(found.st_mode) & 0o077:
        return (
            f"{where} may be read or written by other users (mode {stat.S_IMODE(found.st_mode):o})"
        )
    return None


def ask(where: Path, room: str, by: str) -> bool:
    """Ask for a compaction of ``room``; ``False`` when one already waits (nothing changes).

    The bound holds under writers at once: the count and the write are made under an exclusive
    lock on ``<where>/.lock``."""
    if not is_room(room):
        raise AskError(f"not a room id: {room[:80]!r}")
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    wrong = check_directory(where)
    if wrong:
        raise AskError(wrong)
    path = where / f"{room}{SUFFIX}"
    lock = os.open(where / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.lexists(path):
            return False
        if sum(1 for _ in where.glob(f"*{SUFFIX}")) >= MOST:
            raise AskError(f"{MOST} asks already wait; the compact program takes them up first")
        _write(where, path, room, by)
    finally:
        os.close(lock)  # the lock goes with it
    return True


def _write(where: Path, path: Path, room: str, by: str) -> None:
    body = json.dumps({"room": room, "by": by[:200], "at": time.time()}).encode()
    tmp = where / f".{room}.{os.getpid()}{TMP}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
        os.replace(tmp, path)
    except OSError:
        done(tmp)
        raise


def waiting(where: Path, room: str) -> bool:
    return is_room(room) and os.path.lexists(where / f"{room}{SUFFIX}")


def _read(path: Path) -> bytes | str:
    """The ask's bytes, or why it is not an ask file (a link, a FIFO, a directory, another
    user's file, longer than :data:`CAP`): opened without following a link or blocking."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as err:
        return f"cannot be opened ({err.strerror or type(err).__name__})"
    try:
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode):
            return "is not a regular file"
        if found.st_uid != os.getuid():
            return "belongs to another user"
        data = os.read(fd, CAP + 1)
    finally:
        os.close(fd)
    return data if len(data) <= CAP else f"is longer than {CAP} bytes"


def _clean_temp(where: Path) -> None:
    now = time.time()
    for tmp in where.glob(f".*{TMP}"):
        try:
            if now - os.lstat(tmp).st_mtime > STALE_S:
                tmp.unlink()
        except OSError:
            continue


Log = Callable[[str], None]


def pending(where: Path, log: Log | None = None, said: set[str] | None = None) -> list[Ask]:
    """The asks that wait, oldest first. A file that is not an ask file (``_read``) is skipped
    and logged once (``said`` remembers what was logged); a regular file of ours that cannot be
    parsed is dropped (and removed). A spool directory that is not ours and private gives no
    asks, logged once. Temporary files left by a failed write are removed."""
    said = set() if said is None else said
    say = log or (lambda _line: None)
    if not where.exists():
        return []
    wrong = check_directory(where)
    if wrong:
        if wrong not in said:
            said.add(wrong)
            say(f"asks not read: {wrong}")
        return []
    _clean_temp(where)
    found: list[Ask] = []
    for path in sorted(where.glob(f"*{SUFFIX}")):
        got = _ask(path)
        if isinstance(got, Ask):
            found.append(got)
        elif got and path.name not in said:
            said.add(path.name)
            say(f"ask file {path.name[:120]!r} skipped: it {got}")
    return sorted(found, key=lambda a: a.at)


def _ask(path: Path) -> Ask | str | None:
    """The ask in ``path``; why it was skipped; or ``None`` when it was dropped."""
    room = path.name[: -len(SUFFIX)]
    data = _read(path)
    if isinstance(data, str):
        return data
    try:
        parsed = json.loads(data)
        by, at = str(parsed["by"]), float(parsed["at"])
    except (ValueError, KeyError, TypeError):
        done(path)
        return None
    if is_room(room) and parsed.get("room") == room:
        return Ask(room, by, at, path)
    done(path)
    return None


def done(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
