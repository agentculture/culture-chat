"""The part two state as one structure, as text lines and as doctor checks.

Everything here is read from the state files and the node's store; nothing connects to Postgres
or to the gateway (see the package text). The age of the node's copy of people and grants is
counted from the wall time of the node's last successful read, so it keeps growing while the node
or Postgres is down, and the report says which of the two it is.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from culture_chat.observe import compactions, files

#: Seconds without a successful read after which Postgres counts as not answering. The node reads
#: at least once a second and gives a read 10 seconds at most (``db.connect``): five seconds is
#: chosen, not measured, so that a read that hangs shows before its own timeout.
READ_STALE = 5.0


def _postgres(state: Path, now: float) -> dict[str, Any]:
    seen = files.view(state, files.NODE_FILE, now)
    if not seen["configured"]:
        return {"configured": False}
    fields = seen["fields"]
    last_ok = fields.get("last_ok_at")
    age = None if not isinstance(last_ok, (int, float)) else round(max(0.0, now - last_ok), 1)
    failing = fields.get("failing")
    answers = bool(seen["running"] and failing is None and age is not None and age <= READ_STALE)
    return {
        "configured": True,
        "node_running": seen["running"],
        "node_why_not": seen["why_not"],
        "node_seen_s_ago": seen["seen_s_ago"],
        "answers": answers,
        "why": failing if isinstance(failing, str) else None,
        "copy_age_s": age,
        "expired": bool(fields.get("expired")),
    }


def _program(state: Path, name: str, now: float) -> dict[str, Any]:
    seen = files.view(state, name, now)
    if not seen["configured"]:
        return {"configured": False}
    fields = seen["fields"]
    out = {
        "configured": True,
        "running": seen["running"],
        "why_not": seen["why_not"],
        "seen_s_ago": seen["seen_s_ago"],
        "values_s_ago": seen["values_s_ago"],
        "gateway_hold": bool(fields.get("holding")),
        "hold_reason": fields.get("hold_reason") if fields.get("holding") else None,
        "failing": fields.get("failing") if isinstance(fields.get("failing"), str) else None,
    }
    if "waiting" in fields:
        out["waiting"] = fields["waiting"]
        out["waiting_at_least"] = bool(fields.get("waiting_at_least"))
    return out


def collect(state: Path, now: float | None = None) -> dict[str, Any]:
    clock = time.time() if now is None else now
    return {
        "postgres": _postgres(state, clock),
        "embed": _program(state, files.EMBED_FILE, clock),
        "compact": _program(state, files.COMPACT_FILE, clock),
        "compactions": compactions.last_per_room(state / "node.db", clock),
    }


def _ago(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 120 else f"{seconds / 60:.0f} min"


def _postgres_line(pg: dict[str, Any]) -> str:
    if not pg["configured"]:
        return "postgres: the node has reported no database here"
    age = "no read yet" if pg["copy_age_s"] is None else f"copy {_ago(pg['copy_age_s'])} old"
    if not pg["node_running"]:
        return (
            f"postgres: unknown, the node is not running ({pg['node_why_not']}, last seen "
            f"{_ago(pg['node_seen_s_ago'])} ago); {age} at that time and growing"
        )
    if pg["answers"]:
        return f"postgres: answers; {age}"
    why = f" ({pg['why']})" if pg["why"] else ""
    expired = "; person sessions are closed" if pg["expired"] else ""
    return f"postgres: does not answer{why}; {age}{expired}"


def _program_line(name: str, program: dict[str, Any]) -> str:
    if not program["configured"]:
        return f"{name}: not run on this node"
    if not program["running"]:
        waiting = program.get("waiting")
        last = "" if waiting is None else f", {waiting} waiting then"
        return (
            f"{name}: not running ({program['why_not']}), last seen "
            f"{_ago(program['seen_s_ago'])} ago; its values are old, from "
            f"{_ago(program['values_s_ago'])} ago{last}"
        )
    bits = ["running"]
    if "waiting" in program:
        more = "at least " if program["waiting_at_least"] else ""
        bits.append(f"{more}{program['waiting']} waiting to be embedded")
    if program["gateway_hold"]:
        bits.append(f"the gateway said hold ({program['hold_reason'] or 'no reason'})")
    else:
        bits.append("the gateway did not say hold")
    if program["failing"]:
        bits.append(f"failing: {program['failing']}")
    return f"{name}: " + "; ".join(bits)


def lines(report: dict[str, Any]) -> list[str]:
    out = [
        _postgres_line(report["postgres"]),
        _program_line("embed", report["embed"]),
        _program_line("compact", report["compact"]),
    ]
    found = report["compactions"]
    if found["error"]:
        out.append(f"compactions: {found['error']}")
    elif not found["rooms"]:
        out.append("compactions: none yet")
    for room in found["rooms"]:
        name = room["name"] or room["room"]
        when = "unknown time" if room["last_s_ago"] is None else f"{_ago(room['last_s_ago'])} ago"
        out.append(f"compaction: room {name}: last {when} ({room['count']} in all)")
    return out


def _check(ident: str, passed: bool, message: str, fix: str = "") -> dict[str, Any]:
    return {
        "id": ident,
        "passed": passed,
        "severity": "info" if passed else "error",
        "message": message,
        "remediation": "" if passed else fix,
    }


def checks(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The doctor's checks for the part two state. A program never run here is not a failure;
    one that was run and is not running now is, and so is a Postgres that does not answer."""
    pg = report["postgres"]
    found = [
        _check(
            "postgres_answers",
            not pg["configured"] or pg["answers"],
            _postgres_line(pg),
            "start Postgres, or the node (culture-chat service start); see docs/database.md",
        )
    ]
    for name in ("embed", "compact"):
        program = report[name]
        found.append(
            _check(
                f"{name}_running",
                not program["configured"] or program["running"],
                _program_line(name, program),
                f"start it: culture-chat service start (the {name} unit), then check its log",
            )
        )
    if report["compactions"]["error"]:
        found.append(_check("compactions_readable", False, report["compactions"]["error"]))
    else:
        text = "; ".join(line for line in lines(report) if line.startswith("compaction"))
        found.append(_check("last_compactions", True, text or "compactions: none yet"))
    return found
