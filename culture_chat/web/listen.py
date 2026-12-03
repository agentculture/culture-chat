"""The web program's one listener: a Unix socket of mode 0600 in a directory only its user enters.

The private network proof is believed only because no one but the program's own user can write
to this socket (spec claim c56): the proxy runs as that user and forwards to it. So the program
refuses to start when the socket's directory is not a directory owned by its user with no
permission for group or others (a missing one is made with mode 0700), and it makes the socket
under ``umask 0177`` and sets 0600 again. There is no TCP listener, and no option makes one.
That another user's connection is refused is then the kernel's file-mode check.

One exception, off unless asked for (``--proxy-group``): a proxy that runs as another user and
may not override file modes (a confined daemon) reaches the socket through one named group. The
directory must then exist already, belong to the program's user and to that group, and give the
group no more than read and enter (no write, nothing for others); the socket is made 0660 and
must carry that group (the directory's setgid bit gives it, or the user's own membership). The
proof then rests on that group: every process in it can sign in as any approved person.
"""

from __future__ import annotations

import asyncio
import grp
import os
import socket
import stat
from collections.abc import Awaitable, Callable
from pathlib import Path

from culture_chat.web.httpio import LIMITS


class ListenError(Exception):
    """The socket cannot be made safely; the message names the path and why."""


def group_id(name: str) -> int:
    """The id of the group ``name`` (a name or a number); a :class:`ListenError` if unknown."""
    if name.isascii() and name.isdigit():
        return int(name)
    try:
        return grp.getgrnam(name).gr_gid
    except (KeyError, ValueError):
        raise ListenError(f"no group named {name!r} on this machine") from None


_ACLS = ("system.posix_acl_access", "system.posix_acl_default")


def refuse_acl(path: Path) -> None:
    """Refuse ``path`` when it carries an access control list.

    A list can give a user outside the group the socket while the mode still reads 2750 or
    0660 (the group bits then show the list's mask), so the mode check alone would pass.
    """
    try:
        names = os.listxattr(path, follow_symlinks=False)
    except OSError:  # a filesystem without extended attributes has no lists either
        return
    if any(name in _ACLS for name in names):
        raise ListenError(
            f"{path} carries an access control list, which could open the socket to users "
            f"outside the proxy group (setfacl -b {path})"
        )


def check_shared_directory(directory: Path, gid: int) -> None:
    """Refuse ``directory`` unless it is the user's, of group ``gid``, at most 0750 (+setgid)."""
    try:
        info = directory.lstat()
    except OSError as err:
        raise ListenError(
            f"cannot read {directory}: {err.strerror or err} (with --proxy-group the "
            "directory is made beforehand: yours, of that group, mode 2750)"
        ) from None
    if not stat.S_ISDIR(info.st_mode):
        raise ListenError(f"{directory} is not a directory (a link is refused too)")
    if info.st_uid != os.getuid():
        raise ListenError(f"{directory} belongs to another user")
    if info.st_gid != gid:
        raise ListenError(f"{directory} is of group {info.st_gid}, not the proxy group {gid}")
    mode = stat.S_IMODE(info.st_mode) & 0o777
    if mode & 0o027 or mode & 0o050 != 0o050:
        raise ListenError(
            f"{directory} has mode {mode:04o}: with --proxy-group the group reads and enters, "
            "writes nothing, and others get nothing (chmod 2750 it)"
        )
    refuse_acl(directory)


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
    path: Path,
    handler: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
    gid: int | None = None,
) -> asyncio.AbstractServer:
    """The listener on ``path`` after the checks above: 0600, or 0660 of group ``gid``."""
    if gid is None:
        check_directory(path.parent)
    else:
        check_shared_directory(path.parent, gid)
    clear_stale(path)
    old = os.umask(0o177)
    try:
        server = await asyncio.start_unix_server(handler, path=str(path), limit=LIMITS.line + 2)
    finally:
        os.umask(old)
    if gid is None:
        os.chmod(path, 0o600)
        return server
    try:
        _share(path, gid)
    except ListenError:
        server.close()
        path.unlink(missing_ok=True)
        raise
    return server


def _share(path: Path, gid: int) -> None:
    """Give the 0600 socket to group ``gid`` and only then open it to the group (0660)."""
    if path.lstat().st_gid != gid:
        try:
            os.chown(path, -1, gid)
        except OSError:
            raise ListenError(
                f"{path} did not take the proxy group {gid}: set the directory's setgid bit "
                f"(chmod g+s {path.parent}) or join the group"
            ) from None
    refuse_acl(path)  # one inherited from above the directory would open with the mode
    # The group is the one the operator named, checked above; others get nothing.
    os.chmod(path, 0o660)  # nosec B103
