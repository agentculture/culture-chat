"""Explain catalog — markdown keyed by command-path tuples (stable-contract).

Every noun/verb registered in the CLI has an entry: the agent-first verbs in
:mod:`.catalog`, each chat group in its own module's ``EXPLAIN``.
"""

from __future__ import annotations

from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.explain.catalog import ENTRIES


def _entries() -> dict[tuple[str, ...], str]:
    from culture_chat.cli._registry import explain_entries

    return {**ENTRIES, **explain_entries()}


def resolve(path: tuple[str, ...]) -> str:
    entries = _entries()
    if path in entries:
        return entries[path]
    display = " ".join(path) if path else "<root>"
    raise CliError(
        code=EXIT_USER_ERROR,
        message=f"no explain entry for: {display}",
        remediation="list entries with: culture-chat explain culture-chat",
    )


def known_paths() -> list[tuple[str, ...]]:
    return list(_entries().keys())
