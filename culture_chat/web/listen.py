"""The web program's one listener: a Unix socket of mode 0600 in a directory only its user enters.

The private network proof is believed only because no one but the program's own user can write
to this socket (spec claim c56): the proxy runs as that user and forwards to it. So the program
refuses to start when the socket's directory is not a directory owned by its user with no
permission for group or others (a missing one is made with mode 0700), and it makes the socket
under ``umask 0177`` and sets 0600 again. There is no TCP listener, and no option makes one.
That another user's connection is refused is then the kernel's file-mode check.
"""

from __future__ import annotations

import asyncio
import os
import socket
import stat
from collections.abc import Awaitable, Callable
from pathlib import Path

from culture_chat.web.httpio import LIMITS


class ListenError(Exception):
    """The socket cannot be made safely; the message names the path and why."""


def check_directory(directory: Path) -> None:
    """Make ``directory`` (0700) if missing; refuse one wider than 0700 or not the user's own."""
    if not directory.exists() and not directory.is_symlink():
        try:
            directory.mkdir(mode=0o700)
        except OSError as err:
            raise ListenError(f"cannot make {directory}: {err.strerror or err}") from None
        os.chmod(directory, 0o700)
    try:
        info = directory.lstat()
    except OSError as err:
        raise ListenError(f"cannot read {directory}: {err.strerror or err}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise ListenError(f"{directory} is not a directory (a link is refused too)")
    if info.st_uid != os.getuid():
        raise ListenError(f"{directory} belongs to another user")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise ListenError(
            f"{directory} has mode {mode:04o}: only its user may enter the socket's directory "
            "(chmod 700 it, or name another with --listen-unix)"
        )


def clear_stale(path: Path) -> None:
    """Remove a stale socket file at ``path``; refuse a live one or anything else."""
    if not path.exists() and not path.is_symlink():
        return
    if not stat.S_ISSOCK(path.lstat().st_mode):
        raise ListenError(f"{path} exists and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.connect(str(path))
    except OSError:
        path.unlink()
        return
    finally:
        probe.close()
    raise ListenError(f"a program is already listening on {path}")


async def open_listener(
    path: Path, handler: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
) -> asyncio.AbstractServer:
    """The listener on ``path``, mode 0600, after the checks above."""
    check_directory(path.parent)
    clear_stale(path)
    old = os.umask(0o177)
    try:
        server = await asyncio.start_unix_server(handler, path=str(path), limit=LIMITS.line + 2)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    return server
