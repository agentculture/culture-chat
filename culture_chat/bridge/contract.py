"""The culture-agents control API schemas the bridge uses, and checks against them.

The schemas are vendored in ``agents_contract/`` (see its README for the source
commit) and validated with culture-chat's own standard-library validator. Every
request the bridge sends and every answer it reads goes through :func:`problems`.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

from culture_chat.protocol import schema_subset as ss

#: The culture-agents commit the files in ``agents_contract/`` were copied from.
SOURCE_COMMIT = "4ba1948"
#: The control API version those schemas define (``api.json`` -> ``api_version``).
API_VERSION = "4.0"
ID_BASE = "https://culture.dev/contract/agents/"
FILES = (
    "common.json",
    "control-action.json",
    "event.json",
    "run.json",
    "error.json",
    "version.json",
    "capabilities.json",
)

#: Payload name -> the schema it must validate against.
TARGETS: dict[str, str] = {
    "version": "version.json",
    "run": "run.json",
    "submit_request": "control-action.json#/$defs/submit_request",
    "submit_response": "control-action.json#/$defs/submit_response",
    "answer_request": "control-action.json#/$defs/answer_request",
    "accepted_response": "control-action.json#/$defs/accepted_response",
    "event": "event.json",
    "event_page": "event.json#/$defs/event_page",
    "error": "error.json",
    "caller_ref": "common.json#/$defs/caller_ref",
}


def schema_dir() -> Path:
    return Path(__file__).resolve().parent / "agents_contract"


@functools.lru_cache(maxsize=1)
def registry() -> ss.Registry:
    folder = schema_dir()
    return ss.Registry({name: json.loads((folder / name).read_text("utf-8")) for name in FILES})


@functools.lru_cache(maxsize=None)
def _validator(target: str) -> ss.Validator:
    return ss.Validator(registry(), target, ID_BASE + "index")


def problems(payload: str, instance: Any) -> list[str]:
    """Why ``instance`` is not a valid ``payload`` (a :data:`TARGETS` name); empty when it is."""
    found = _validator(TARGETS.get(payload, payload)).errors(instance)
    return [f"{e.keyword} at {list(e.path)}: {e.message}"[:300] for e in found]
