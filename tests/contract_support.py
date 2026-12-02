"""Loaders for the protocol contract tests (``contract/``), standard library only."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from culture_chat.protocol import schema_subset as ss

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT = REPO_ROOT / "contract"
FIXTURES = CONTRACT / "fixtures"
PROTOCOL_DOC = REPO_ROOT / "docs" / "protocol" / "v1.md"
ID_BASE = "https://culture.dev/contract/chat/"
DRAFT = "https://json-schema.org/draft/2020-12/schema"

#: The event types of protocol version 1. Each has ``contract/<type>.json``.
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

#: Frame files and the frame names (``$defs``) each must define.
FRAME_FILES = {
    "link.json": (
        "hello",
        "resume",
        "resync",
        "event",
        "caught_up",
        "ack",
        "refuse",
        "ping",
        "pong",
        "bye",
    ),
    "client.json": (
        "hello",
        "welcome",
        "send",
        "sent",
        "subscribe",
        "event",
        "caught_up",
        "error",
        "ping",
        "pong",
        "rooms",
        "rooms_page",
        "members",
        "members_page",
        "threads",
        "threads_page",
        "presence",
        "presence_page",
        "peers",
        "peers_page",
    ),
}

#: The only objects allowed to stay open: (file, path to the object schema).
OPEN_OBJECTS = {
    ("envelope.json", ("properties", "data")),
    ("client.json", ("$defs", "send", "properties", "data")),
}


def schema_files() -> list[Path]:
    return sorted(CONTRACT.glob("*.json"))


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_schemas() -> dict[str, dict]:
    return {p.name: load_json(p) for p in schema_files()}


def registry() -> ss.Registry:
    return ss.Registry(load_schemas())


def validator_for(target: str, reg: ss.Registry | None = None) -> ss.Validator:
    """A validator for ``file.json`` or ``file.json#/$defs/name``."""
    return ss.Validator(reg or registry(), target, ID_BASE + "index")


def fixtures(kind: str) -> list[Path]:
    return sorted((FIXTURES / kind).glob("*/*.json"))


def fixture_target(path: Path) -> str:
    """``fixtures/<kind>/<stem>/<target>.<label>.json`` -> a schema reference."""
    stem = path.parent.name
    target = path.name.split(".", 1)[0]
    return f"{stem}.json" if target == "root" else f"{stem}.json#/$defs/{target}"


def fixture_keyword(path: Path) -> str:
    """The keyword an invalid fixture is named to fail on: ``<target>.<keyword>-<why>.json``."""
    label = path.name.split(".", 1)[1].removesuffix(".json")
    return label.split("-", 1)[0]


def iter_subschemas(node: Any, path: tuple = ()) -> Iterator[tuple[tuple, Any]]:
    """Yield (path, node) for every dict in a schema document."""
    if isinstance(node, dict):
        yield path, node
        for key, value in node.items():
            yield from iter_subschemas(value, path + (key,))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from iter_subschemas(value, path + (index,))


def schema_nodes(schema: dict) -> Iterator[tuple[tuple, dict]]:
    """Every subschema (not the name maps ``properties`` and ``$defs`` themselves)."""
    for path, node in iter_subschemas(schema):
        if path and path[-1] in ("properties", "$defs"):
            continue
        yield path, node


def unsupported_keywords(schema: dict) -> list[tuple[tuple, str]]:
    found = []
    for path, node in schema_nodes(schema):
        if path and path[-1] == "const":
            continue
        if len(path) >= 2 and path[-2] in ("enum", "const"):
            continue
        for key in node:
            if key not in ss.SUPPORTED:
                found.append((path, key))
    return found


def open_objects(name: str, schema: dict) -> list[tuple]:
    """Object schemas that neither close themselves nor narrow a ``$ref``."""
    found = []
    for path, node in schema_nodes(schema):
        if "not" in path or "$ref" in node:
            continue
        is_object = node.get("type") == "object" or "properties" in node
        if is_object and node.get("additionalProperties") is not False:
            if (name, path) not in OPEN_OBJECTS:
                found.append(path)
    return found


def refs_in(schema: dict) -> Iterator[str]:
    for _, node in iter_subschemas(schema):
        if isinstance(node.get("$ref"), str):
            yield node["$ref"]


def doc_sections(text: str) -> dict[str, str]:
    """``### `<event type>``` heading -> the section text up to the next heading."""
    sections: dict[str, str] = {}
    parts = re.split(r"^### `([a-z.]+)`\s*$", text, flags=re.MULTILINE)
    for index in range(1, len(parts), 2):
        body = parts[index + 1]
        sections[parts[index]] = re.split(r"^#{1,3} ", body, flags=re.MULTILINE)[0]
    return sections
