"""The protocol's JSON Schemas (``contract/``), loaded once, and checks against them.

Shapes are never copied into code: the server and the client read the same
files the contract tests read. In a wheel the schemas ship as
``culture_chat/_contract`` (see ``pyproject.toml``); in a source tree they are
read from ``contract/`` at the repository root.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

from culture_chat.protocol import schema_subset as ss

ID_BASE = "https://culture.dev/contract/chat/"

#: Event types the federation code names on their own.
ROOM_CREATE = "room.create"
ROOM_SCOPE = "room.scope"

#: The event types of protocol version 1; each has ``contract/<type>.json``. The last two
#: were added in D3 part two, which version 1 allows (a node that does not know a type
#: stores and forwards it and delivers it to no client).
EVENT_TYPES = (
    "node.start",
    "room.create",
    "room.update",
    "room.scope",
    "member.join",
    "member.leave",
    "message.post",
    "thread.close",
    "presence.update",
    "run.notice",
    "room.compaction",
)

#: Types without a ``room`` field (``room.create``'s own id is the room id).
ROOMLESS_TYPES = frozenset({"node.start", "room.create", "presence.update"})


def contract_dir() -> Path:
    """Where the schemas are: inside the package when installed, else the source tree."""
    here = Path(__file__).resolve().parent.parent
    packaged = here / "_contract"
    if (packaged / "common.json").is_file():
        return packaged
    source = here.parent / "contract"
    if (source / "common.json").is_file():
        return source
    raise FileNotFoundError("the protocol schemas (contract/) are not installed")


@functools.lru_cache(maxsize=1)
def registry() -> ss.Registry:
    folder = contract_dir()
    schemas = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")}
    return ss.Registry(schemas)


@functools.lru_cache(maxsize=None)
def validator(target: str) -> ss.Validator:
    """A validator for ``file.json`` or ``file.json#/$defs/name``."""
    return ss.Validator(registry(), target, ID_BASE + "index")


def problems(target: str, instance: Any) -> list[str]:
    """Why ``instance`` does not validate against ``target``; empty when it does."""
    return [
        f"{e.keyword} at {list(e.path)}: {e.message}" for e in validator(target).errors(instance)
    ]


def is_valid(target: str, instance: Any) -> bool:
    return not validator(target).errors(instance)


def canonical_problem(value: Any, path: str = "$") -> str | None:
    """Why a value breaks the version 1 limits on signed JSON, or ``None``.

    No floating-point number, no ``null``, only ASCII keys, and no string that
    UTF-8 cannot encode (a lone surrogate), so the signing input is canonical.
    """
    if value is None:
        return f"{path} is null"
    if isinstance(value, float):
        return f"{path} is a floating-point number"
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return f"{path} holds a lone surrogate"
        return None
    if isinstance(value, list):
        return _canonical_list_problem(value, path)
    if isinstance(value, dict):
        return _canonical_dict_problem(value, path)
    return None


def _canonical_list_problem(value: list, path: str) -> str | None:
    for index, item in enumerate(value):
        found = canonical_problem(item, f"{path}[{index}]")
        if found:
            return found
    return None


def _canonical_dict_problem(value: dict, path: str) -> str | None:
    for key, item in value.items():
        if not isinstance(key, str) or not key.isascii():
            return f"{path} has a key that is not ASCII"
        found = canonical_problem(item, f"{path}.{key}")
        if found:
            return found
    return None
