"""Import agent accounts from each node's agentirc ``accounts.json`` (docs/accounts.md).

The rules are the protocol's "When two account sources disagree": an account
is taken from the file of the node its mesh id names, so the result depends on
the set of files and never on the order they are read. The import can be run
again; it changes only what differs and says what it decided.

A source stores each secret as an unsalted SHA-256. Nothing here keeps that
digest: the import hashes it with scrypt (``wrapped``), the account signs in
with the same secret, and the first sign-in replaces the hash with a scrypt
hash of the secret itself (``Accounts.verify``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from culture_chat.server.accounts import MESH_ID, STATES, Accounts, direct_entry, hash_matches

NODE = re.compile(r"^[a-z0-9]{1,32}\Z")
_HEX64 = re.compile(r"^[0-9a-f]{64}\Z")


class SourceError(ValueError):
    """A source cannot be read; nothing is imported."""


def read_source(node: str, path: str | Path) -> list[dict[str, Any]]:
    """The accounts of one agentirc file, checked as agentirc checks it (all or nothing)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise SourceError(f"{node}: cannot read {path}: {type(err).__name__}") from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise SourceError(f"{node}: not an agentirc accounts file of version 1")
    records = data.get("accounts")
    if not isinstance(records, list):
        raise SourceError(f"{node}: 'accounts' must be a list")
    seen: set[str] = set()
    for index, raw in enumerate(records):
        _check_record(node, index, raw, seen)
    return records


def _check_record(node: str, index: int, raw: Any, seen: set[str]) -> None:
    """One account of a source, or :class:`SourceError`; ``seen`` holds the nicks so far."""
    nick = raw.get("nick") if isinstance(raw, dict) else None
    if not isinstance(nick, str) or not nick:
        raise SourceError(f"{node}: accounts[{index}] has no nick")
    if nick.lower() in seen:
        raise SourceError(f"{node}: {nick!r} repeats a nick (case apart)")
    seen.add(nick.lower())
    if not isinstance(raw.get("secret_sha256"), str) or not _HEX64.match(raw["secret_sha256"]):
        raise SourceError(f"{node}: accounts[{index}] ({nick}): bad secret_sha256")
    if raw.get("state") not in STATES:
        raise SourceError(f"{node}: accounts[{index}] ({nick}): bad state")
    if not isinstance(raw.get("role"), str) or not isinstance(raw.get("grants", {}), dict):
        raise SourceError(f"{node}: accounts[{index}] ({nick}): bad role or grants")


def _conflict(kind: str, agent: str, source: str, detail: str, resolution: str) -> dict[str, str]:
    return {
        "kind": kind,
        "agent": agent,
        "source": source,
        "detail": detail,
        "resolution": resolution,
    }


def _decide(files: dict[str, list[dict[str, Any]]]) -> tuple[dict, list[dict]]:
    """What each source says is the account, and the conflicts between the sources."""
    wanted: dict[str, dict[str, Any]] = {}
    conflicts: list[dict[str, str]] = []
    for node, records in files.items():
        for raw in records:
            nick = raw["nick"]
            owner = nick.split("-", 1)[0]
            if not MESH_ID.match(nick) or len(nick) > 96:
                conflicts.append(
                    _conflict(
                        "not_a_mesh_id",
                        nick,
                        node,
                        "the nick is not <node>-<agent>",
                        "not imported",
                    )
                )
            elif owner == node:
                wanted[nick] = raw
            elif owner in files:
                theirs = next((r for r in files[owner] if r["nick"] == nick), None)
                there = f"{owner} has it as {theirs['state']}" if theirs else f"{owner} lacks it"
                conflicts.append(
                    _conflict(
                        "foreign_copy_ignored",
                        nick,
                        node,
                        f"{node}'s file holds it as {raw['state']}; {there}",
                        f"taken from the file of {owner}, the node its id names",
                    )
                )
            else:
                conflicts.append(
                    _conflict(
                        "unknown_node",
                        nick,
                        node,
                        f"no file was given for node {owner}",
                        "not imported",
                    )
                )
    return wanted, conflicts


def _entry(raw: dict[str, Any], node: str) -> dict[str, Any]:
    fields = direct_entry(raw["secret_sha256"])  # scrypt over the digest: "wrapped"
    return {
        **fields,
        "wrapped": True,
        "state": raw["state"],
        "role": raw["role"],
        "grants": dict(raw.get("grants", {})),
        "imported": {"node": node, "source": dict(fields)},
    }


def _apply(data: dict[str, Any], nick: str, raw: dict[str, Any], report: dict[str, Any]) -> None:
    node = nick.split("-", 1)[0]
    entry = data["agents"].get(nick)
    if entry is None:
        data["agents"][nick] = _entry(raw, node)
        report["added"].append({"agent": nick, "state": raw["state"]})
    elif "imported" not in entry:
        report["conflicts"].append(
            _conflict(
                "local_account_kept",
                nick,
                node,
                "an account added on this node has the same id",
                "kept as it is; the source's copy is not imported",
            )
        )
    else:
        changed = []
        if not hash_matches(raw["secret_sha256"], entry["imported"]["source"]):
            entry.update(_entry(raw, node))
            changed.append("secret")
        entry.pop("bridge", None)  # an imported account is never a bridge identity
        entry.pop("web", None)  # nor the web program's account
        entry.pop("compactor", None)  # nor the compact program's
        entry.pop("embed", None)  # nor the embed program's
        entry.pop("owner", None)  # nor anyone's personal agent
        for key in ("state", "role"):
            if entry.get(key) != raw[key]:
                entry[key] = raw[key]
                changed.append(key)
        if entry.get("grants") != raw.get("grants", {}):
            entry["grants"] = dict(raw.get("grants", {}))
            changed.append("grants")
        if changed:
            report["updated"].append({"agent": nick, "changed": sorted(changed)})
        else:
            report["unchanged"].append(nick)


def run_import(accounts: Accounts, sources: dict[str, str | Path]) -> dict[str, Any]:
    """Import ``{node: path}`` into ``accounts`` and return the report.

    Any source that cannot be read stops the import before anything is written.
    """
    for node in sources:
        if not NODE.match(node):
            raise SourceError(f"{node!r} is not a node name ([a-z0-9]{{1,32}})")
    files = {node: read_source(node, sources[node]) for node in sorted(sources)}
    wanted, conflicts = _decide(files)
    report: dict[str, Any] = {"added": [], "updated": [], "unchanged": [], "conflicts": conflicts}
    with accounts.edit() as data:
        for nick in sorted(wanted):
            _apply(data, nick, wanted[nick], report)
        for nick in sorted(data["agents"]):
            owner = data["agents"][nick].get("imported", {}).get("node")
            if owner in files and nick not in wanted:
                report["conflicts"].append(
                    _conflict(
                        "absent_from_source",
                        nick,
                        owner,
                        "the account is no longer in its source's file",
                        "kept as it is; revoke it in the source to lock it out",
                    )
                )
    report["conflicts"].sort(key=lambda c: (c["kind"], c["agent"], c["source"]))
    return report
