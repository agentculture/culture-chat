"""The part two state as one structure, as text lines and as doctor checks.

Everything here is read from the state files and the node's store; nothing connects to Postgres
or to the gateway (see the package text). The age of the node's copy of people and grants is
counted from the wall time of the node's last successful read, so it keeps growing while the node
or Postgres is down, and the report says which of the two it is.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from culture_chat.observe import compactions, files
from culture_chat.service import failures

#: Seconds without a successful read after which Postgres counts as not answering. The node reads
#: at least once a second and gives a read 10 seconds at most (``db.connect``): five seconds is
#: chosen, not measured, so that a read that hangs shows before its own timeout.
READ_STALE = 5.0

#: What ``systemctl --user is-active`` says of a unit stopped, not failed, and the state of a unit
#: whose file is not there: with a clean stop of the program, it was stopped on purpose.
QUIET_UNIT = frozenset({"not installed", "inactive"})
NOT_INSTALLED = "not installed"
#: The field in which the embed program names the model it asks for.
MODEL = "model"
#: The unit of each program that keeps a state file, by its key in :func:`collect`'s ``units``.
UNIT_OF_FILE = {files.NODE_FILE: "server", files.EMBED_FILE: "embed", files.COMPACT_FILE: "compact"}


def _on_purpose(seen: dict[str, Any], unit: str) -> bool:
    """A program that stopped cleanly (its last write says so) and whose unit is not installed,
    or is installed and inactive (stopped, not failed): it was stopped on purpose, not lost."""
    return seen.get("why_not") == "stopped" and unit in QUIET_UNIT


def _postgres(state: Path, now: float, unit: str = NOT_INSTALLED) -> dict[str, Any]:
    seen = files.view(state, files.NODE_FILE, now)
    if not seen["configured"]:
        return {"configured": False}
    fields = seen["fields"]
    last_ok = fields.get("last_ok_at")
    age = None if not isinstance(last_ok, (int, float)) else round(max(0.0, now - last_ok), 1)
    failing = _db_reason(fields.get("failing"), always=True)
    answers = bool(seen["running"] and failing is None and age is not None and age <= READ_STALE)
    return {
        "configured": True,
        "node_running": seen["running"],
        "node_why_not": seen["why_not"],
        "node_seen_s_ago": seen["seen_s_ago"],
        "node_unit": unit,
        "node_stopped_on_purpose": _on_purpose(seen, unit),
        "answers": answers,
        "why": failing if isinstance(failing, str) else None,
        "copy_age_s": age,
        "expired": bool(fields.get("expired")),
    }


def _db_reason(text: Any, always: bool) -> str | None:
    """A failure as a state file may show it. A file written by an earlier build may hold the
    chat database's own failure text (libpq's, which names hosts and roles): it is shown only as
    a fixed reason. ``always`` for the node's file, whose failures are all the database's."""
    if not isinstance(text, str):
        return None
    if failures.is_state_reason(text):
        return text
    if always or text.startswith(_DB_TEXTS):
        return failures.state_reason(text, "DatabaseError")
    return text


#: How the chat database's own failure texts begin (``db.connect``).
_DB_TEXTS = ("the chat database failed", "could not connect to the chat database")


def _program(state: Path, name: str, now: float, unit: str = NOT_INSTALLED) -> dict[str, Any]:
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
        "unit": unit,
        "stopped_on_purpose": _on_purpose(seen, unit),
        "gateway_hold": bool(fields.get("holding")),
        "hold_reason": fields.get("hold_reason") if fields.get("holding") else None,
        "failing": _db_reason(fields.get("failing"), always=False),
    }
    model = fields.get(MODEL)
    if isinstance(model, str) and model.isprintable():
        out[MODEL] = model[:200]
    if "waiting" in fields:
        out["waiting"] = fields["waiting"]
        out["waiting_at_least"] = bool(fields.get("waiting_at_least"))
    return out


def collect(
    state: Path, now: float | None = None, units: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """The part two state. ``units`` is what systemd says of the ``server``, ``embed`` and
    ``compact`` units (``systemctl --user is-active``, or ``not installed``), as ``service
    status`` reads it; a unit it does not name counts as not installed."""
    clock = time.time() if now is None else now
    unit = dict(units or {})
    return {
        "postgres": _postgres(state, clock, unit.get("server", NOT_INSTALLED)),
        "embed": _program(state, files.EMBED_FILE, clock, unit.get("embed", NOT_INSTALLED)),
        "compact": _program(state, files.COMPACT_FILE, clock, unit.get("compact", NOT_INSTALLED)),
        "compactions": compactions.last_per_room(state / "node.db", clock),
    }


def _ago(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 120 else f"{seconds / 60:.0f} min"


def _postgres_line(pg: dict[str, Any]) -> str:
    if not pg["configured"]:
        return "postgres: the node has reported no database here"
    age = "no read yet" if pg["copy_age_s"] is None else f"copy {_ago(pg['copy_age_s'])} old"
    if not pg["node_running"]:
        why = "stopped on purpose" if pg["node_stopped_on_purpose"] else pg["node_why_not"]
        return (
            f"postgres: unknown, the node is not running ({why}{_unit(pg['node_unit'])}, last "
            f"seen {_ago(pg['node_seen_s_ago'])} ago); {age} at that time and growing"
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
        why = "stopped on purpose" if program["stopped_on_purpose"] else program["why_not"]
        return (
            f"{name}: not running ({why}{_unit(program['unit'])}), last seen "
            f"{_ago(program['seen_s_ago'])} ago; its values are old, from "
            f"{_ago(program['values_s_ago'])} ago{last}"
        )
    bits = ["running", *_model(program)]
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


def _model(program: dict[str, Any]) -> list[str]:
    """The model the program said it asks for (the embed program's ``model``), if it said one."""
    return [f"{MODEL} {program[MODEL]}"] if MODEL in program else []


def _unit(unit: str) -> str:
    return "" if unit == NOT_INSTALLED else f"; its unit is {unit}"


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
    if found.get("left_out"):
        out.append(
            f"compactions: {found['left_out']} more room(s) not listed (only the "
            f"{len(found['rooms'])} with the newest compaction are)"
        )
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
    """The doctor's checks for the part two state. A program never run here is not a failure, nor
    one stopped on purpose (a clean stop, its unit not installed or inactive); one that was run
    and is not running now otherwise is, and so is a Postgres that does not answer while the node
    runs or should run."""
    pg = report["postgres"]
    found = [
        _check(
            "postgres_answers",
            not pg["configured"] or pg["answers"] or pg["node_stopped_on_purpose"],
            _postgres_line(pg),
            "start Postgres, or the node (culture-chat service start); see docs/database.md",
        )
    ]
    for name in ("embed", "compact"):
        program = report[name]
        found.append(
            _check(
                f"{name}_running",
                not program["configured"] or program["running"] or program["stopped_on_purpose"],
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
