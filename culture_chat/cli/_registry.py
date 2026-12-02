"""The one list of CLI verb groups.

Each name is a module ``culture_chat.cli._commands.<name>`` with a
``register(sub)`` function. A chat group module also carries its own docs:

- ``EXPLAIN``: ``{path tuple: markdown}`` for every path it registers, merged
  into ``culture-chat explain``;
- ``COMMANDS``: ``[(path tuple, one-line summary)]``, listed by ``learn``,
  ``overview`` and ``cli overview``.

Adding a group means adding its module and one name to :data:`GROUPS`; no
other file changes.
"""

from __future__ import annotations

import importlib
from types import ModuleType

GROUPS: tuple[str, ...] = (
    "whoami",
    "learn",
    "explain",
    "overview",
    "doctor",
    "cli",
    "server",
    "accounts",
    "rooms",
    "messages",
    "presence",
    "service",
    "links",
    "peers",
    "bridge",
    "people",
    "database",
    "web",
    "embed",
    "compact",
)


def modules() -> list[ModuleType]:
    return [importlib.import_module(f"culture_chat.cli._commands.{name}") for name in GROUPS]


def explain_entries() -> dict[tuple[str, ...], str]:
    merged: dict[tuple[str, ...], str] = {}
    for module in modules():
        merged.update(getattr(module, "EXPLAIN", {}))
    return merged


def command_summaries() -> list[tuple[tuple[str, ...], str]]:
    found: list[tuple[tuple[str, ...], str]] = []
    for module in modules():
        found.extend(getattr(module, "COMMANDS", ()))
    return found
