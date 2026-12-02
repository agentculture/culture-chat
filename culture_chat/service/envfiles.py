"""The secret files a unit names with ``EnvironmentFile=``: where they live and their mode.

A unit never carries a password or a key; it names a file of mode 0600 under the state
directory that holds ``NAME=value`` lines. Nothing here reads a file's content: only its
mode, its owner and its directory are checked, and no message quotes anything but the path,
the mode and why. Every env file gets the same check (:func:`check_env_file`): a link, a file
of another user, a mode wider than 0600, or a directory that another user may write into is
refused.

- ``db.env``: the node's database address and password (the node only: its role migrates).
- ``gateway.env``: the model gateway's key (``embed`` and ``compact``).
- ``web.env``: the web program's account and its secret (``CULTURE_CHAT_AGENT``,
  ``CULTURE_CHAT_CREDENTIAL``) and its database address as a login role of ``culture_chat_web``
  (``CULTURE_CHAT_PG_DSN``; ``web`` only).
- ``embed.env``: the same three for the embed program, its role a member of
  ``culture_chat_embed`` (``embed`` only).
- ``compact.env``: the compact program's account and its secret (``CULTURE_CHAT_AGENT``,
  ``CULTURE_CHAT_CREDENTIAL``; ``compact`` only). It holds no database address: the compact
  program reads and writes only through the node.
- ``bridge.env``: the bridge account's secret (the bridge).

Each program that touches the database names only its own file, so none holds another's
password and the web and embed programs never connect as the node's role (migration 0005).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

DATABASE_ENV = "db.env"
GATEWAY_ENV = "gateway.env"
BRIDGE_ENV = "bridge.env"
WEB_ENV = "web.env"
EMBED_ENV = "embed.env"
COMPACT_ENV = "compact.env"


class EnvFileError(ValueError):
    """A secret file (or its directory) that is not safe: the message says why."""


def env_path(state: Path, name: str) -> Path:
    return state / name


def check_env_file(path: Path) -> bool:
    """False when ``path`` is missing; raise :class:`EnvFileError` when it is not safe.

    Reads the metadata only, with ``lstat``: a symlink is refused (its target could be swapped
    for a file the owner does not control), and so are a file of another user, a mode wider
    than 0600, and a directory that is not the user's own or that group or others may write.
    """
    _check_parent(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise EnvFileError(f"{path} must be a plain file, not a link or directory")
    if info.st_uid != os.getuid():
        raise _not_yours(path)
    mode = stat.S_IMODE(info.st_mode)
    if mode & ~0o600:
        raise EnvFileError(f"{path} has mode {mode:04o}; it must be 0600 or narrower")
    return True


def _not_yours(path: Path) -> EnvFileError:
    return EnvFileError(f"{path} belongs to another user; it must be this user's own")


def _check_parent(directory: Path) -> None:
    try:
        info = directory.stat()
    except FileNotFoundError:
        return
    if info.st_uid not in (os.getuid(), 0):
        raise _not_yours(directory)
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o022:
        raise EnvFileError(
            f"{directory} has mode {mode:04o}: group or others may replace the secret files in "
            "it; it must not be writable by them"
        )


def check_private_directory(directory: Path) -> bool:
    """False when ``directory`` is missing; raise :class:`EnvFileError` unless it is a directory
    of this user's (not a link) with no permission for group or others (0700).

    The web program refuses to start when its socket's directory is wider; this lets ``service
    install --with-web`` say so first.
    """
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise EnvFileError(f"{directory} must be a directory, not a link or a file")
    if info.st_uid != os.getuid():
        raise _not_yours(directory)
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise EnvFileError(
            f"{directory} has mode {mode:04o}; the web program's socket directory must be 0700"
        )
    return True
