"""Read people, grants and consents from a copy of an irc-lens SQLite database.

The shape comes from irc-lens' own source (read, never its data): ``src/irc_lens/access_store.py``
(``users(email, role, state, nickname)``, ``grants(email, resource_kind, resource, level)``) and
``src/irc_lens/guest_store.py`` (``consents(email, ip, tos_version, privacy_version, ts, train,
agent_nick)``, ``bans(email, ip, reason, ts)``, ``deletions(email, ts, removed)`` holding only a
hash of the address, and ``passwords(email, hash)``).

Nothing here touches Postgres. Only the columns that are carried are selected (never ``ip``,
never ``reason``), and the connection denies a read of ``passwords.hash`` at the SQLite level,
so a password hash cannot reach memory even by a mistaken query (``QUERIES`` lists every
statement this module runs).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from culture_chat.db import DatabaseError

#: Most restrictive last: a person found in two places gets the later state of the two.
STATE_ORDER = ("approved", "invited", "removed", "deleted", "banned")
#: irc-lens' grant levels and the chat's level for each: ``read`` is read, and ``write`` and
#: ``ask`` are write. A level this table lacks is carried as read (never as write) and counted.
LEVELS = {"read": "read", "write": "write", "ask": "write"}
ROOM_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

QUERIES = {
    "users": "SELECT email, state, {nick} FROM users",
    "grants": "SELECT email, resource_kind, resource, level FROM grants",
    "consents": "SELECT email, tos_version, privacy_version, ts, train FROM consents",
    "bans": "SELECT email FROM bans",
    "deletions": "SELECT COUNT(*) FROM deletions",
}


class SourceError(DatabaseError, ValueError):
    """The irc-lens copy cannot be read, or the room mapping file is bad."""


@dataclass
class Source:
    people: dict[str, dict] = field(default_factory=dict)  # email -> {state, nickname}
    users: set[str] = field(default_factory=set)  # the addresses with a row in ``users``
    grants: list[tuple[str, str, str, str]] = field(default_factory=list)
    consents: list[tuple[str, str, str, int, bool]] = field(default_factory=list)
    ip_only_bans: int = 0
    deletions: int = 0  # records, which hold a hash of the address: nothing to carry
    notes: dict[str, int] = field(default_factory=dict)  # why something was not carried


def _deny_password_hash(action, arg1, arg2, _db, _trigger) -> int:
    # SQLite hands over table and column names as declared, so compare folded to lower case.
    if (
        action == sqlite3.SQLITE_READ
        and isinstance(arg1, str)
        and isinstance(arg2, str)
        and arg1.lower() == "passwords"
        and arg2.lower() == "hash"
    ):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def open_source(path: str | Path) -> sqlite3.Connection:
    """The copy, opened read-only, with every read of ``passwords.hash`` denied."""
    path = Path(path)
    if not path.is_file():
        raise SourceError(f"the irc-lens copy {str(path)!r} is not a file")
    try:
        con = sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True)
        con.set_authorizer(_deny_password_hash)
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1")
    except sqlite3.Error as exc:
        raise SourceError(f"the irc-lens copy cannot be opened as a database: {exc}") from None
    return con


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in con.execute(f'PRAGMA table_info("{table}")')}


def _rows(con: sqlite3.Connection, table: str, query: str | None = None) -> list[tuple]:
    """The rows of ``table`` (none when the copy has no such table, as in an older store)."""
    if not _columns(con, table):
        return []
    try:
        return con.execute(query or QUERIES[table]).fetchall()
    except sqlite3.Error as exc:
        raise SourceError(f"the irc-lens copy's {table} table cannot be read: {exc}") from None


def _worse(a: str, b: str) -> str:
    return a if STATE_ORDER.index(a) >= STATE_ORDER.index(b) else b


def _clean(email: object) -> str:
    return str(email or "").strip().lower()


def _read_users(con: sqlite3.Connection, src: Source) -> None:
    notes = src.notes
    nick = "nickname" if "nickname" in _columns(con, "users") else "NULL"
    for email, state, nickname in _rows(con, "users", QUERIES["users"].format(nick=nick)):
        email = _clean(email)
        if "@" not in email:
            notes["users_without_address"] = notes.get("users_without_address", 0) + 1
            continue
        mapped = state if state in ("approved", "invited", "removed") else "removed"
        if mapped != state:
            notes["unknown_state_treated_as_removed"] = (
                notes.get("unknown_state_treated_as_removed", 0) + 1
            )
        old = src.people.get(email)
        src.users.add(email)
        src.people[email] = {
            "state": _worse(old["state"], mapped) if old else mapped,
            "nickname": (nickname or "") if not old else old["nickname"],
        }


def _read_bans(con: sqlite3.Connection, src: Source) -> None:
    for (email,) in _rows(con, "bans"):
        email = _clean(email)
        if "@" not in email:
            src.ip_only_bans += 1
            continue
        old = src.people.get(email, {"nickname": ""})
        src.people[email] = {"state": "banned", "nickname": old["nickname"]}


def read_source(con: sqlite3.Connection) -> Source:
    """Everything carried, mapped to the chat's states; what is not carried is counted in notes."""
    src = Source()
    _read_users(con, src)
    _read_bans(con, src)
    for email, kind, resource, level in _rows(con, "grants"):
        src.grants.append((_clean(email), str(kind), str(resource), str(level)))
    for email, tos, privacy, ts, train in _rows(con, "consents"):
        src.consents.append((_clean(email), str(tos), str(privacy), int(ts), bool(train)))
    deletions = _rows(con, "deletions")
    src.deletions = deletions[0][0] if deletions else 0
    return src


def load_room_map(path: str | Path | None) -> dict[str, str]:
    """A mapping file: a JSON object of IRC channel (``#Ops``) to the chat room value to use."""
    if path is None:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SourceError(f"the room mapping file cannot be read as JSON: {exc}") from None
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and v for k, v in data.items()
    ):
        raise SourceError("the room mapping file must be a JSON object of channel to room")
    return data


def _room_name(channel: str) -> str | None:
    """The room name a ``#Name`` channel maps to, or ``None`` when it has no valid one."""
    name = channel[1:] if channel.startswith("#") else channel
    name = re.sub(r"[A-Z]", lambda m: m.group().lower(), name)
    return name if ROOM_NAME.match(name) and channel.startswith("#") else None


def _place(
    name: str,
    group: list[str],
    ids: list[str],
    mapped: dict[str, str],
    reports: tuple[list[list[str]], list[str], list[str]],
) -> None:
    """Map one room name's channels to its room, or report why not (conflict, none, many)."""
    conflicts, no_room, ambiguous = reports
    if len(group) > 1:
        conflicts.append(sorted(group))
    elif not ids:
        no_room.append(name)
    elif len(ids) > 1:
        ambiguous.append(name)
    else:
        mapped[group[0]] = ids[0]


def map_rooms(
    channels: set[str], overrides: dict[str, str], node_rooms: dict[str, list[str]] | None = None
) -> tuple[dict[str, str], dict]:
    """Channel to room **id**, and what could not be mapped.

    A grant's room is compared with a room's id (the id of its ``room.create`` event), so the
    value written is an id, never a name. A channel the mapping file names takes the file's
    value as it is. Any other ``#Name`` becomes the room name ``name`` by the protocol's rule
    (``docs/protocol/v1.md``: no ``#``, ASCII letters lowercased, and the result must match the
    room name pattern), and ``node_rooms`` (room name to the ids of the rooms of that name, as
    the node's ``rooms`` query gives them) says which room that is. Not mapped, and reported
    by name: ``unmappable`` (no valid name), ``conflicts`` (two channels with one name),
    ``no_room`` (the node has no room of that name) and ``ambiguous`` (it has more than one);
    their grants are not carried, and a later run carries them once the room exists.
    """
    node_rooms = node_rooms or {}
    mapped: dict[str, str] = {}
    unmappable: list[str] = []
    by_name: dict[str, list[str]] = {}
    for channel in sorted(channels):
        if channel in overrides:
            mapped[channel] = overrides[channel]
            continue
        name = _room_name(channel)
        if name is not None:
            by_name.setdefault(name, []).append(channel)
        else:
            unmappable.append(channel)
    conflicts: list[list[str]] = []
    no_room: list[str] = []
    ambiguous: list[str] = []
    for name, group in sorted(by_name.items()):
        _place(name, group, node_rooms.get(name, []), mapped, (conflicts, no_room, ambiguous))
    return mapped, {
        "unmappable": unmappable,
        "conflicts": conflicts,
        "no_room": no_room,
        "ambiguous": ambiguous,
    }
