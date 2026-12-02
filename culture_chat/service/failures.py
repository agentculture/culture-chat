"""What a failure of the chat's Postgres is called where a log line is not enough.

libpq's messages name the host, the address, the port and the role, and one that fits on one line
keeps them all (``failed to resolve host '<name>'``, ``password authentication failed for user
...``). So a tool's or the driver's own text is never shown outside the log: ``db/backup`` says
one of the fixed messages of :data:`KNOWN_FAILURES` (:func:`known_failure`), and a state file
(``status``, ``doctor``) holds one reason of the small fixed set :data:`REASONS` plus the
exception's class name (:func:`state_reason`). The full, redacted text stays in the program's log.

Standard library only: the node, the observers and the CLI import it without psycopg.
"""

from __future__ import annotations

from collections.abc import Callable

#: What the tools' and the driver's messages say, in the order to look for it, and what is said
#: instead. A libpq message names the host, the address, the port and the user, so the text
#: itself is never shown: only a fixed message for a shape known to be safe, else none.
KNOWN_FAILURES = (
    ("password authentication failed", "the server refused the password"),
    ("no pg_hba.conf entry", "the server has no entry that lets this client in"),
    ("no password supplied", "the server asked for a password and none was supplied"),
    ("connection refused", "the connection was refused: no server answers at the address"),
    # libpq's last line when nothing listens (the line before it says "Connection refused")
    (
        "is the server running on that host",
        "the connection was refused: no server answers at the address",
    ),
    ("could not translate host name", "the host name could not be resolved"),
    ("failed to resolve host", "the host name could not be resolved"),
    ("name or service not known", "the host name could not be resolved"),
    ("temporary failure in name resolution", "the host name could not be resolved"),
    ("timeout expired", "the connection timed out"),
    ("timed out", "the connection timed out"),
    ('role "', "the role does not exist"),  # only with "does not exist": see known_failure
    ('database "', "the database does not exist"),
    ("server version mismatch", "the tool's version differs from the server's: use PostgreSQL 17"),
    ("permission denied", "the role lacks a permission the tool needs"),
    ("already exists", "an object already exists in the target database"),
)


def known_failure(text: str) -> str:
    """A fixed message for the failure ``text`` reports, or an empty string."""
    low = " ".join(text.lower().split())
    for needle, message in KNOWN_FAILURES:
        if needle in low and (needle[-1] != '"' or "does not exist" in low):
            return message
    return ""


RESOLVE = "cannot resolve the host"
REFUSED = "connection refused"
AUTH = "authentication refused"
TIMEOUT = "timed out"
SCHEMA = "schema not usable"
OTHER = "other"
#: The only reasons a state file says why the chat database failed.
REASONS = (RESOLVE, REFUSED, AUTH, TIMEOUT, SCHEMA, OTHER)
#: The fixed messages of :data:`KNOWN_FAILURES`, by the reason a state file gives for them.
_BY_MESSAGE = {
    "the host name could not be resolved": RESOLVE,
    "the connection was refused: no server answers at the address": REFUSED,
    "the server refused the password": AUTH,
    "the server has no entry that lets this client in": AUTH,
    "the server asked for a password and none was supplied": AUTH,
    "the role does not exist": AUTH,
    "the connection timed out": TIMEOUT,
}
#: How a state file's text begins: what a reader may show as it is.
PREFIX = "the chat database: "
_CLASS_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def reason_of(text: str, kind: str = "") -> str:
    """The one reason of :data:`REASONS` for a failure's ``text`` (and its class name)."""
    if kind == "SchemaError":
        return SCHEMA
    found = _BY_MESSAGE.get(known_failure(text))
    if found:
        return found
    return SCHEMA if "schema" in text.lower() else OTHER


def _class_name(kind: str) -> str:
    return kind if kind and set(kind) <= _CLASS_CHARS and len(kind) <= 64 else "Exception"


def state_reason(text: str, kind: str) -> str:
    """What a state file holds for a failure of the chat database: a fixed reason and the
    exception's class name, never the failure's own text."""
    return f"{PREFIX}{reason_of(text, kind)} ({_class_name(kind)})"


def is_state_reason(text: str) -> bool:
    """Whether ``text`` is exactly what :func:`state_reason` writes."""
    if not text.startswith(PREFIX) or not text.endswith(")") or " (" not in text:
        return False
    reason, _, kind = text[len(PREFIX) : -1].rpartition(" (")
    return reason in REASONS and _class_name(kind) == kind


_LOGGED: dict[int, str] = {}


def logged_reason(err: BaseException, log: Callable[[str], None]) -> str:
    """:func:`state_reason` for ``err``; its full (already redacted) text goes to ``log``, once
    while it stays the same, and nowhere else."""
    text = str(err) or type(err).__name__
    if _LOGGED.get(id(log)) != text:
        _LOGGED[id(log)] = text
        log(text)
    return state_reason(text, type(err).__name__)
