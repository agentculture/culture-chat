"""The secret files a unit names with ``EnvironmentFile=``: where they live and their mode.

A unit never carries a password or a key; it names a file of mode 0600 under the state
directory that holds ``NAME=value`` lines. Nothing here reads a file's content: only its
mode is checked, and no message quotes anything but the path and the mode.

- ``db.env``: the database address and password (the node, ``web`` and ``embed``).
- ``gateway.env``: the model gateway's key (``embed`` and ``compact``).
- ``web.env``: the web program's account and its secret (``CULTURE_CHAT_AGENT``,
  ``CULTURE_CHAT_CREDENTIAL``; ``web`` only).
"""

from __future__ import annotations

import stat
from pathlib import Path

DATABASE_ENV = "db.env"
GATEWAY_ENV = "gateway.env"
BRIDGE_ENV = "bridge.env"
WEB_ENV = "web.env"


class EnvFileError(ValueError):
    """An environment file whose mode is wider than 0600 (or that is not a plain file)."""


def env_path(state: Path, name: str) -> Path:
    return state / name


def check_env_file(path: Path) -> bool:
    """False when ``path`` is missing; raise :class:`EnvFileError` when it is too open.

    Reads the mode only, with ``lstat``: a symlink is refused, since its target could be
    swapped for a file the owner does not control.
    """
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise EnvFileError(f"{path} must be a plain file, not a link or directory")
    mode = stat.S_IMODE(info.st_mode)
    if mode & ~0o600:
        raise EnvFileError(f"{path} has mode {mode:04o}; it must be 0600 or narrower")
    return True
