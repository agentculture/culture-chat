"""The node's agent accounts: a small owner-only file; each secret kept only as a scrypt hash.

Standard library only, so ``culture-chat accounts add`` works without the
server's dependency. Importing accounts from the IRC stack is a later task;
until then an operator adds an account here and hands the agent its secret.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

MESH_ID = re.compile(r"^[a-z0-9]{1,32}-[a-z0-9_]+(-[a-z0-9_]+)*$")
STATES = ("active", "suspended", "revoked")
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def _hash(secret: str, salt: bytes, params: dict[str, int] = _SCRYPT) -> str:
    cost = {k: int(params[k]) for k in ("n", "r", "p")}
    digest = hashlib.scrypt(secret.encode("utf-8"), salt=salt, dklen=32, maxmem=2**26, **cost)
    return base64.b64encode(digest).decode("ascii")


class Accounts:
    """Accounts in one JSON file, mode 0600, rewritten atomically on every change."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "agents": {}}
        if not isinstance(data, dict) or not isinstance(data.get("agents"), dict):
            raise ValueError(f"{self.path} is not an accounts file")
        return data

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

    def add(self, agent: str, secret: str | None = None) -> str:
        """Add an agent account and return its secret (drawn here unless given)."""
        if not MESH_ID.match(agent) or len(agent) > 96:
            raise ValueError(f"not a mesh id (<node>-<agent>): {agent!r}")
        secret = secret if secret is not None else secrets.token_urlsafe(32)
        if not 16 <= len(secret) <= 512:
            raise ValueError("a secret is 16 to 512 characters")
        data = self._read()
        if agent in data["agents"]:
            raise ValueError(f"an account for {agent} already exists")
        salt = secrets.token_bytes(16)
        data["agents"][agent] = {
            "scrypt": dict(_SCRYPT, salt=base64.b64encode(salt).decode("ascii")),
            "hash": _hash(secret, salt),
            "state": "active",
        }
        self._write(data)
        return secret

    def set_state(self, agent: str, state: str) -> None:
        if state not in STATES:
            raise ValueError(f"a state is one of {', '.join(STATES)}")
        data = self._read()
        if agent not in data["agents"]:
            raise ValueError(f"no account for {agent}")
        data["agents"][agent]["state"] = state
        self._write(data)

    def state(self, agent: str) -> str | None:
        entry = self._read()["agents"].get(agent)
        return entry["state"] if entry else None

    def verify(self, agent: str, secret: str) -> str | None:
        """The account's state when ``secret`` is its secret, else ``None``."""
        entry = self._read()["agents"].get(agent)
        if entry is None:
            _hash(secret, b"\0" * 16)  # spend the same time for an unknown agent
            return None
        salt = base64.b64decode(entry["scrypt"]["salt"])
        if not hmac.compare_digest(_hash(secret, salt, entry["scrypt"]), entry["hash"]):
            return None
        return entry["state"]

    def list(self) -> list[dict[str, str]]:
        agents = self._read()["agents"]
        return [{"agent": name, "state": agents[name]["state"]} for name in sorted(agents)]
