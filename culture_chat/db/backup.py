"""Backup and restore of the chat's own database with ``pg_dump`` and ``pg_restore``.

``dump`` writes a custom-format dump of the one database the address names (``pg_dump`` dumps
one database, never the server's other databases or roles) to a new file of mode 0600 that the
operator names: a path inside a git checkout is refused, and so is a path that exists. ``restore``
loads a dump into a database with no tables and refuses any other. Neither prints an address or
a password: the tool gets the password in ``PGPASSWORD``, not on its command line.

The tools come from ``PATH``, or from a command the operator names (``--pg-dump``,
``--pg-restore``), which is how they run in the Postgres container when the host has none; the
address the tool gets can differ (``tool_dsn``: the address as that container sees it).
This module never imports psycopg: it uses the connection it is given.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Sequence

from culture_chat.db import DatabaseError

HOW_TO_RUN = (
    "install the PostgreSQL 17 client tools, or run them in the Postgres container: "
    "--pg-dump 'docker exec -i <container> pg_dump' and --tool-dsn <the address as the "
    "container sees it> (docs/database.md)"
)
TOOL_TIMEOUT = 3600  # seconds


class BackupError(DatabaseError):
    """A backup or restore was refused or failed; the text says why and holds no secret."""


class ToolMissingError(BackupError):
    """The tool is not installed or cannot be run: an environment error, not the operator's input."""


def _tool(name: str, override: str | None) -> list[str]:
    if override:
        command = shlex.split(override)
        if not command:
            raise BackupError(f"--{name.replace('_', '-')} is empty; {HOW_TO_RUN}")
        return command
    found = shutil.which(name)
    if found is None:
        raise ToolMissingError(f"{name} is not on PATH; {HOW_TO_RUN}")
    return [found]


def _in_checkout(path: Path) -> Path | None:
    for parent in (path, *path.parents):
        if (parent / ".git").exists():
            return parent
    return None


def check_destination(dest: str | Path) -> Path:
    """The absolute path of a new dump file, or a refusal."""
    path = Path(os.path.abspath(dest))
    if path.is_symlink() or path.exists():
        raise BackupError(f"{path} already exists: a backup never overwrites a file")
    if not path.parent.is_dir():
        raise BackupError(f"the folder {path.parent} does not exist")
    if _in_checkout(path.parent) is not None:
        raise BackupError(
            f"{path} is inside a git checkout: a dump holds people's addresses and must not "
            "sit in a repository; name a path outside every checkout"
        )
    return path


def _env(dsn: str, tool_dsn: str | None) -> tuple[str, dict[str, str]]:
    from culture_chat.db.connect import split_dsn

    shown, extra = split_dsn(tool_dsn or dsn)
    return shown, {**os.environ, **extra}


#: What the tools' messages say, in the order to look for it, and what is said instead. A
#: libpq message names the host, the address, the port and the user, so the tool's own text is
#: never shown: only a fixed message for a shape known to be safe, else none.
_KNOWN_FAILURES = (
    ("password authentication failed", "the server refused the password"),
    ("no pg_hba.conf entry", "the server has no entry that lets this client in"),
    ("no password supplied", "the server asked for a password and none was supplied"),
    ("connection refused", "the connection was refused: no server answers at the address"),
    ("could not translate host name", "the host name could not be resolved"),
    ("name or service not known", "the host name could not be resolved"),
    ("timeout expired", "the connection timed out"),
    ("timed out", "the connection timed out"),
    ('role "', "the role does not exist"),  # only with "does not exist": see _why
    ('database "', "the database does not exist"),
    ("server version mismatch", "the tool's version differs from the server's: use PostgreSQL 17"),
    ("permission denied", "the role lacks a permission the tool needs"),
    ("already exists", "an object already exists in the target database"),
)


def _why(stderr: str) -> str:
    """A fixed message for the failure the tool reported, or an empty string."""
    low = " ".join(stderr.lower().split())
    for needle, message in _KNOWN_FAILURES:
        if needle in low and (needle[-1] != '"' or "does not exist" in low):
            return message
    return ""


def _with_password_by_name(command: list[str], env: dict[str, str]) -> list[str]:
    """``command``, with ``PGPASSWORD`` passed to a ``docker exec`` by name.

    ``docker exec`` runs the tool in a container, which does not get the client's environment:
    ``-e PGPASSWORD`` (no value) makes the client hand over its own value, so the password is
    never on a command line.
    """
    if "PGPASSWORD" not in env or "PGPASSWORD" in command or len(command) < 2:
        return command
    if Path(command[0]).name not in ("docker", "podman") or command[1] != "exec":
        return command
    return [command[0], "exec", "-e", "PGPASSWORD", *command[2:]]


def _run(command: Sequence[str], env: dict[str, str], name: str, **streams: Any) -> None:
    try:
        done = subprocess.run(  # noqa: S603 - the command is the operator's own
            _with_password_by_name(list(command), env),
            env=env,
            stderr=subprocess.PIPE,
            timeout=TOOL_TIMEOUT,
            **streams,
        )
    except FileNotFoundError:
        raise ToolMissingError(f"{name} could not be run; {HOW_TO_RUN}") from None
    except subprocess.TimeoutExpired:
        raise BackupError(f"{name} did not finish in {TOOL_TIMEOUT} seconds") from None
    if done.returncode != 0:
        why = _why(done.stderr.decode("utf-8", "replace"))
        raise BackupError(f"{name} failed: {why or f'failed (exit {done.returncode})'}")


def dump(
    dsn: str, dest: str | Path, *, pg_dump: str | None = None, tool_dsn: str | None = None
) -> Path:
    """Write the dump of the database at ``dsn`` to the new file ``dest`` (mode 0600)."""
    path = check_destination(dest)
    command = _tool("pg_dump", pg_dump)
    shown, env = _env(dsn, tool_dsn)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)  # whatever the umask
        with os.fdopen(fd, "wb") as out:
            _run(
                [*command, "--format=custom", "--no-owner", "--no-privileges", f"--dbname={shown}"],
                env,
                "pg_dump",
                stdout=out,
            )
    except BaseException:
        path.unlink(missing_ok=True)  # never leave a partial dump
        raise
    return path


def has_tables(conn: Any) -> int:
    """How many tables the database has in its public schema."""
    return conn.execute(
        "SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname = 'public'"
    ).fetchone()[0]


def restore(
    conn: Any,
    dsn: str,
    source: str | Path,
    *,
    pg_restore: str | None = None,
    tool_dsn: str | None = None,
) -> dict[str, int]:
    """Load the dump ``source`` into the empty database ``conn`` and ``dsn`` name.

    Returns the counts of people and grants read back from the restored database.
    """
    path = Path(source)
    if not path.is_file():
        raise BackupError(f"{path} is not a file")
    n = has_tables(conn)
    if n:
        raise BackupError(
            f"the target database already has {n} table(s): a restore goes only into an "
            "empty database; create a new one"
        )
    command = _tool("pg_restore", pg_restore)
    shown, env = _env(dsn, tool_dsn)
    with path.open("rb") as handle:
        _run(
            [*command, "--single-transaction", "--exit-on-error", "--no-owner",
             "--clean", "--if-exists", f"--dbname={shown}"],
            env,
            "pg_restore",
            stdin=handle,
        )  # fmt: skip
    return {
        "people": conn.execute("SELECT count(*) FROM people").fetchone()[0],
        "grants": conn.execute("SELECT count(*) FROM grants").fetchone()[0],
        "consents": conn.execute("SELECT count(*) FROM consents").fetchone()[0],
    }


def tool_missing(pg_dump: str | None = None, pg_restore: str | None = None) -> list[str]:
    """Names of the tools that cannot be found (for a message before work starts)."""
    missing = []
    for name, override in (("pg_dump", pg_dump), ("pg_restore", pg_restore)):
        try:
            _tool(name, override)
        except BackupError:
            missing.append(name)
    return missing
