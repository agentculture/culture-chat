"""Invented agentirc accounts files for the import tests (never a real file)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def sha(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def record(nick: str, secret: str, state: str = "active", role: str = "resident", **extra) -> dict:
    return {
        "nick": nick,
        "secret_sha256": sha(secret),
        "role": role,
        "grants": extra.pop("grants", {"#general": "speak"}),
        "state": state,
        **extra,
    }


def write_source(path: Path, *records: dict) -> Path:
    path.write_text(json.dumps({"version": 1, "accounts": list(records)}), encoding="utf-8")
    return path


# three invented sources, one per node; a secret is the nick plus a fixed tail
def secret_of(nick: str) -> str:
    return nick + "-invented-secret-0123"


def three_sources(base: Path) -> dict[str, Path]:
    def rec(nick: str, state: str = "active") -> dict:
        return record(nick, secret_of(nick), state)

    return {
        "thor": write_source(
            base / "thor.json", rec("thor-alice"), rec("thor-bob", "suspended"), rec("thor-cy")
        ),
        "atlas": write_source(
            base / "atlas.json",
            rec("atlas-dina"),
            rec("atlas-eli", "revoked"),
            # a copy of a thor account that atlas has no business holding
            record("thor-alice", "another-secret-entirely-0000", "revoked"),
            rec("Atlas-Upper"),  # not a mesh id
            rec("zed-ghost"),  # a node whose file is not read
        ),
        "odin": write_source(base / "odin.json", rec("odin-fay"), rec("odin-gus", "suspended")),
    }
