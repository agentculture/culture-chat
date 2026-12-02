"""The node's agent accounts: a small owner-only file; each secret kept only as a scrypt hash.

Standard library only, so ``culture-chat accounts add`` works without the
server's dependency. An operator adds an account here and hands the agent its
secret, or imports the accounts of the IRC stack (``account_import.py``). An
imported account carries an ``imported`` marker and a ``wrapped`` flag until
its first sign-in; ``docs/accounts.md`` says how that works.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MESH_ID = re.compile(r"^[a-z0-9]{1,32}-[a-z0-9_]+(-[a-z0-9_]+)*\Z")
STATES = ("active", "suspended", "revoked")
#: What :meth:`Accounts.owner_entry` says of an ``owner`` that is present but not a lowercase
#: email (a hand edit): never "no owner", which would make the account an unrestricted agent.
#: Such an account opens no session (``signin.py``) and reaches nothing (``access.py``).
UNUSABLE_OWNER = "(unusable)"
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def _is_email(text: str) -> bool:
    """An email as ``contract/common.json`` writes one (lowercase), for a personal agent's owner."""
    from culture_chat.protocol.contract import is_valid

    return is_valid("common.json#/$defs/email", text)


def _is_room_id(text: object) -> bool:
    from culture_chat.protocol.contract import is_valid

    return isinstance(text, str) and is_valid("common.json#/$defs/room_id", text)


def _hash(secret: str, salt: bytes, params: dict[str, int] = _SCRYPT) -> str:
    cost = {k: int(params[k]) for k in ("n", "r", "p")}
    digest = hashlib.scrypt(secret.encode("utf-8"), salt=salt, dklen=32, maxmem=2**26, **cost)
    return base64.b64encode(digest).decode("ascii")


def direct_entry(secret: str) -> dict[str, Any]:
    """The hash fields of an account whose secret is hashed as given, with a fresh salt."""
    salt = secrets.token_bytes(16)
    return {
        "scrypt": dict(_SCRYPT, salt=base64.b64encode(salt).decode("ascii")),
        "hash": _hash(secret, salt),
    }


def hash_matches(material: str, fields: dict[str, Any]) -> bool:
    """Whether ``material`` hashes to ``fields`` (``scrypt`` parameters and salt, and ``hash``)."""
    salt = base64.b64decode(fields["scrypt"]["salt"])
    return hmac.compare_digest(_hash(material, salt, fields["scrypt"]), fields["hash"])


class AccountsFileError(ValueError):
    """The accounts file cannot be read, or is not a valid accounts file.

    ``key`` identifies the version of the file that failed (inode, mtime, size), so a
    caller can report one failure once per change of the file.
    """

    def __init__(self, message: str, key: tuple[int, int, int] | None = None):
        super().__init__(message)
        self.key = key


def _entry_problem(name: Any, entry: Any) -> str | None:
    if not isinstance(entry, dict):
        return f"the entry of {name!r} is not an object"
    if not isinstance(entry.get("state"), str):
        return f"the entry of {name!r} has no state"
    if not isinstance(entry.get("scrypt"), dict) or not isinstance(entry.get("hash"), str):
        return f"the entry of {name!r} has no hash"
    return None


class Accounts:
    """Accounts in one JSON file, mode 0600, rewritten atomically on every change.

    Reads for a sign-in or a check (:meth:`state`, :meth:`verify`, :meth:`is_bridge`)
    parse the file again only when it changed (its inode, mtime or size), so the
    node's per-frame check costs one ``stat``. Edits always read the file afresh.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._cache: tuple[Any, dict[str, Any] | AccountsFileError] | None = None

    def _read(self) -> dict[str, Any]:
        """The whole file, read now; raises :class:`AccountsFileError` when it is not valid."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "agents": {}}
        except (OSError, ValueError) as err:  # unreadable, not UTF-8, or not JSON
            raise AccountsFileError(f"{self.path} cannot be read: {err}") from None
        if not isinstance(data, dict) or not isinstance(data.get("agents"), dict):
            raise AccountsFileError(f"{self.path} is not an accounts file")
        for name, entry in data["agents"].items():
            problem = _entry_problem(name, entry)
            if problem:
                raise AccountsFileError(f"{self.path} is not an accounts file: {problem}")
        return data

    def _file_key(self) -> tuple[int, int, int] | None:
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return None
        except OSError as err:
            raise AccountsFileError(f"{self.path} cannot be read: {err}") from None
        return (info.st_ino, info.st_mtime_ns, info.st_size)

    def agents(self) -> dict[str, Any]:
        """The accounts by mesh id, from memory unless the file changed since the last read.

        Raises :class:`AccountsFileError` (carrying the file's key) while the file is not
        valid. The result is shared: callers must not change it.
        """
        key = self._file_key()
        cached = self._cache
        if cached is None or cached[0] != key:
            try:
                found: dict[str, Any] | AccountsFileError = self._read()["agents"]
            except AccountsFileError as err:
                found = AccountsFileError(str(err), key)
            cached = self._cache = (key, found)
        if isinstance(cached[1], AccountsFileError):  # a fresh one, so no traceback piles up
            raise AccountsFileError(str(cached[1]), cached[1].key)
        return cached[1]

    def load(self) -> tuple[Any, dict[str, Any] | AccountsFileError] | None:
        """Read the file now into what :meth:`adopt` installs; changes nothing here.

        Safe in a thread while the loop reads the cache: it writes no attribute. ``None`` when
        the file cannot even be stat'ed (then :meth:`agents` reports it on the loop)."""
        try:
            key = self._file_key()
        except AccountsFileError:
            return None
        try:
            return key, self._read()["agents"]
        except AccountsFileError as err:
            return key, AccountsFileError(str(err), key)

    def adopt(self, loaded: tuple[Any, dict[str, Any] | AccountsFileError] | None) -> None:
        """Install a :meth:`load` as the cache (on the thread that owns this object)."""
        if loaded is not None:
            self._cache = loaded

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)

    @contextmanager
    def edit(self) -> Iterator[dict[str, Any]]:
        """Read, let the caller change, and write back only when something changed.

        Held under a lock file, so the node upgrading a hash at a sign-in and an
        operator's command never overwrite each other's change.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path.with_name(self.path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = self._read()
            before = json.dumps(data, sort_keys=True)
            yield data
            if json.dumps(data, sort_keys=True) != before or not self.path.exists():
                self._write(data)
        finally:
            os.close(fd)

    def add(self, agent: str, secret: str | None = None) -> str:
        """Add an agent account and return its secret (drawn here unless given)."""
        if not MESH_ID.match(agent) or len(agent) > 96:
            raise ValueError(f"not a mesh id (<node>-<agent>): {agent!r}")
        secret = secret if secret is not None else secrets.token_urlsafe(32)
        if not 16 <= len(secret) <= 512:
            raise ValueError("a secret is 16 to 512 characters")
        with self.edit() as data:
            if agent in data["agents"]:
                raise ValueError(f"an account for {agent} already exists")
            data["agents"][agent] = dict(direct_entry(secret), state="active")
        return secret

    def set_state(self, agent: str, state: str) -> None:
        """Change an account added here. An imported one changes in its source."""
        if state not in STATES:
            raise ValueError(f"a state is one of {', '.join(STATES)}")
        with self.edit() as data:
            entry = data["agents"].get(agent)
            if entry is None:
                raise ValueError(f"no account for {agent}")
            if "imported" in entry:
                raise ValueError(
                    f"{agent} was imported: change it in the IRC stack's accounts file "
                    "and run 'accounts import' again"
                )
            entry["state"] = state

    def set_bridge(self, agent: str, on: bool) -> None:
        """Mark an account added here as a bridge identity of this node, or clear the mark.

        The mark lets the account post a message marked as run output
        (``docs/bridge.md``). It is local state: an imported account cannot carry it.
        """
        self._set_mark(agent, "bridge", on, "a bridge identity")

    def set_web(self, agent: str, on: bool) -> None:
        """Mark an account added here as this node's web program, or clear the mark.

        Only a session of such an account may open a session for a person, naming the proof
        it checked (``docs/protocol/client-v2.md``). Local state, like the bridge mark.
        """
        self._set_mark(agent, "web", on, "the web program's account")

    def set_compactor(self, agent: str, on: bool) -> None:
        """Mark an account added here as this node's compact program, or clear the mark.

        Only such an account may send a ``room.compaction``, and it sends nothing else but
        the join and leave that make it a member (``docs/protocol/v1.md``). Local state.
        """
        self._set_mark(agent, "compactor", on, "the compact program's account")

    def set_owner(self, agent: str, email: str | None) -> None:
        """Make an account added here the personal agent of a person (an email), or not.

        A personal agent reaches only the rooms its person holds a grant for, and takes a
        mention only from that person (``docs/protocol/client-v2.md``). Local state.
        """
        if email is not None:
            email = email.lower()
            if not _is_email(email):
                raise ValueError(f"not an email address: {email!r}")
        self._set_mark(agent, "owner", email or False, "a personal agent", value=email)

    def set_embed(self, agent: str, rooms: list[str] | None) -> None:
        """Mark an account added here as this node's embed program, naming the room ids it may
        read, or clear the mark (``None``). Such an account sends nothing and is sent only the
        events of those rooms, without joining them (``docs/protocol/client-v2.md``)."""
        if rooms is not None:
            if not rooms or not all(_is_room_id(room) for room in rooms):
                raise ValueError("the embed mark names one or more room ids (<node>.<epoch>.<seq>)")
            rooms = sorted(set(rooms))
        self._set_mark(agent, "embed", rooms is not None, "the embed program's", value=rooms)

    def _set_mark(self, agent: str, mark: str, on: Any, what: str, value: Any = True) -> None:
        with self.edit() as data:
            entry = data["agents"].get(agent)
            if entry is None:
                raise ValueError(f"no account for {agent}")
            if "imported" in entry:
                raise ValueError(
                    f"{agent} was imported: an imported account is never {what}; "
                    "add that account here with 'accounts add'"
                )
            if on:
                entry[mark] = value
            else:
                entry.pop(mark, None)

    def is_bridge(self, agent: str) -> bool:
        """Whether the account is marked as a bridge identity (as the file says now).

        Only the boolean ``true`` on an account added here counts, so a hand edit to
        anything else, or a mark on an imported entry, is not honoured.
        """
        entry = self.agents().get(agent)
        return entry is not None and self.is_bridge_entry(entry)

    def is_web(self, agent: str) -> bool:
        """Whether the account carries the web mark (as the file says now); as strict as bridge."""
        entry = self.agents().get(agent)
        return entry is not None and self.is_web_entry(entry)

    def is_compactor(self, agent: str) -> bool:
        """Whether the account carries the compactor mark (as the file says now)."""
        entry = self.agents().get(agent)
        return entry is not None and self.is_compactor_entry(entry)

    def embed_rooms(self, agent: str) -> frozenset[str] | None:
        """The rooms the embed mark names (as the file says now); ``None`` without the mark."""
        entry = self.agents().get(agent)
        return None if entry is None else self.embed_entry(entry)

    def owner_of(self, agent: str) -> str | None:
        """The person (email) whose personal agent the account is, ``None``, or
        :data:`UNUSABLE_OWNER`."""
        entry = self.agents().get(agent)
        return None if entry is None else self.owner_entry(entry)

    def state(self, agent: str) -> str | None:
        entry = self.agents().get(agent)
        return entry["state"] if entry else None

    def verify(self, agent: str, secret: str) -> str | None:
        """The account's state when ``secret`` is its secret, else ``None``.

        An imported account whose hash is still ``wrapped`` is checked through the
        SHA-256 of the secret (what the IRC stack stored); on a match its entry is
        rewritten as a scrypt hash of the secret itself.
        """
        entry = self.agents().get(agent)
        if entry is None:
            _hash(secret, b"\0" * 16)  # spend the same time for an unknown agent
            return None
        wrapped = bool(entry.get("wrapped"))
        material = hashlib.sha256(secret.encode("utf-8")).hexdigest() if wrapped else secret
        salt = base64.b64decode(entry["scrypt"]["salt"])
        if not hmac.compare_digest(_hash(material, salt, entry["scrypt"]), entry["hash"]):
            return None
        if wrapped:
            self._upgrade(agent, entry["hash"], secret)
        return entry["state"]

    def _upgrade(self, agent: str, wrapped_hash: str, secret: str) -> None:
        with self.edit() as data:
            entry = data["agents"].get(agent)
            if entry and entry.get("wrapped") and entry["hash"] == wrapped_hash:
                entry.update(direct_entry(secret))
                entry.pop("wrapped")

    def list(self) -> list[dict[str, str]]:
        agents = self._read()["agents"]
        return [
            dict(
                {"agent": name, "state": agents[name]["state"]},
                **({"bridge": True} if self.is_bridge_entry(agents[name]) else {}),
                **({"web": True} if self.is_web_entry(agents[name]) else {}),
                **({"compactor": True} if self.is_compactor_entry(agents[name]) else {}),
                **_embed_field(self.embed_entry(agents[name])),
                **(
                    {"owner": self.owner_entry(agents[name])}
                    if self.owner_entry(agents[name])
                    else {}
                ),
            )
            for name in sorted(agents)
        ]

    @staticmethod
    def is_bridge_entry(entry: dict[str, Any]) -> bool:
        return entry.get("bridge") is True and "imported" not in entry

    @staticmethod
    def is_web_entry(entry: dict[str, Any]) -> bool:
        return entry.get("web") is True and "imported" not in entry

    @staticmethod
    def is_compactor_entry(entry: dict[str, Any]) -> bool:
        return entry.get("compactor") is True and "imported" not in entry

    @staticmethod
    def embed_entry(entry: dict[str, Any]) -> frozenset[str] | None:
        """The rooms an entry's embed mark names; ``None`` without one (or imported); a mark
        that is there but malformed (a hand edit) names no room, and still marks."""
        if "imported" in entry or "embed" not in entry:
            return None
        rooms = entry["embed"]
        if not isinstance(rooms, list) or not all(_is_room_id(room) for room in rooms):
            return frozenset()
        return frozenset(rooms)

    @staticmethod
    def owner_entry(entry: dict[str, Any]) -> str | None:
        """The owner's email when the entry names a valid one; ``None`` when it names none (or
        was imported: an imported account carries no mark); :data:`UNUSABLE_OWNER` when an
        ``owner`` is there but is not a lowercase email (a hand edit), which fails closed."""
        if "imported" in entry or "owner" not in entry:
            return None
        owner = entry["owner"]
        return owner if isinstance(owner, str) and _is_email(owner) else UNUSABLE_OWNER


def _embed_field(rooms: frozenset[str] | None) -> dict[str, Any]:
    return {} if rooms is None else {"embed": sorted(rooms)}
