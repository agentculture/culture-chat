"""Import people, grants and consents from a copy of irc-lens' data into the chat's registry.

Reads the copy with :mod:`culture_chat.db.irclens_source` (never a password hash) and writes
``people``, ``grants`` and ``consents`` through the connection it is given, in that
connection's one transaction: the caller commits, or rolls back for a dry run. This module
never imports psycopg. It prints nothing; its results are counts, and addresses appear only
when asked for (``list_people``).

States: irc-lens ``approved``, ``invited`` and ``removed`` are carried as they are; an address
with a ban is ``banned`` whatever its user state says; an unknown state becomes ``removed``.
The node refuses every state but ``approved``, so a person who may not sign in at irc-lens
cannot sign in after the import. Running it again changes nothing that did not change in the
copy (``docs/people-import.md``).
"""

from __future__ import annotations

from typing import Any

from culture_chat.db.irclens_source import WRITE_LEVELS, Source, map_rooms

STATES = ("approved", "invited", "removed", "banned", "deleted")


def source_counts(src: Source) -> dict[str, Any]:
    """The counts of the copy (what the operator records as "before")."""
    per_state = dict.fromkeys(STATES, 0)
    for person in src.people.values():
        per_state[person["state"]] += 1
    kinds: dict[str, int] = {}
    for _email, kind, _res, level in src.grants:
        key = f"{kind}/{level}"
        kinds[key] = kinds.get(key, 0) + 1
    return {
        "people": per_state,
        "people_total": len(src.people),
        "grants": len(src.grants),
        "grants_by_kind_and_level": dict(sorted(kinds.items())),
        "consents": len(src.consents),
        "ip_only_bans": src.ip_only_bans,
        "deletion_records": src.deletions,
    }


def registry_counts(conn: Any) -> dict[str, Any]:
    """The counts of the chat's registry (what the operator records as "after")."""
    per_state = dict.fromkeys(STATES, 0)
    for state, n in conn.execute("SELECT state, count(*) FROM people GROUP BY state"):
        per_state[state] = n
    return {
        "people": per_state,
        "people_total": sum(per_state.values()),
        "grants": conn.execute("SELECT count(*) FROM grants").fetchone()[0],
        "consents": conn.execute("SELECT count(*) FROM consents").fetchone()[0],
    }


def _bump(counts: dict[str, int], key: str, n: int = 1) -> None:
    counts[key] = counts.get(key, 0) + n


def _outcome(row: Any) -> str:
    """What an upsert did: no row back is unchanged, ``xmax = 0`` is an insert, else an update."""
    if row is None:
        return "unchanged"
    return "added" if row[0] else "updated"


def _write_people(conn: Any, src: Source) -> dict[str, int]:
    done = {"added": 0, "updated": 0, "unchanged": 0}
    for email, person in sorted(src.people.items()):
        row = conn.execute(
            "INSERT INTO people (email, display_name, state) VALUES (%s, %s, %s) "
            "ON CONFLICT (email) DO UPDATE SET display_name = EXCLUDED.display_name, "
            "state = EXCLUDED.state, updated_at = now() "
            "WHERE (people.display_name, people.state) "
            "IS DISTINCT FROM (EXCLUDED.display_name, EXCLUDED.state) "
            "RETURNING (xmax = 0)",
            (email, person["nickname"], person["state"]),
        ).fetchone()
        done[_outcome(row)] += 1
    return done


def _write_grants(conn: Any, src: Source, rooms: dict[str, str]) -> dict[str, int]:
    done = {"added": 0, "unchanged": 0}
    skipped: dict[str, int] = {}
    wanted: set[tuple[str, str]] = set()
    for email, kind, resource, level in src.grants:
        if email not in src.people:
            _bump(skipped, "person_not_in_users")
        elif kind != "channel":
            _bump(skipped, "not_a_channel_grant")
        elif level not in WRITE_LEVELS:
            _bump(skipped, "read_only_or_unknown_level")
        elif resource not in rooms:
            _bump(skipped, "room_not_mapped")
        else:
            wanted.add((email, rooms[resource]))
    for email, room in sorted(wanted):
        row = conn.execute(
            "INSERT INTO grants (email, room) VALUES (%s, %s) ON CONFLICT DO NOTHING "
            "RETURNING 1",
            (email, room),
        ).fetchone()
        done["unchanged" if row is None else "added"] += 1
    done["not_carried"] = sum(skipped.values())
    done["not_carried_by_reason"] = skipped  # type: ignore[assignment]
    return done


def _write_consents(conn: Any, src: Source) -> dict[str, int]:
    done = {"added": 0, "unchanged": 0, "not_carried": 0}
    for email, tos, privacy, ts, train in src.consents:
        if email not in src.people:
            done["not_carried"] += 1  # a guest's consent: the guest is not a person here
            continue
        row = conn.execute(
            "INSERT INTO consents (email, tos_version, privacy_version, train, consented_at) "
            "VALUES (%s, %s, %s, %s, to_timestamp(%s)) ON CONFLICT DO NOTHING RETURNING 1",
            (email, tos, privacy, train, ts),
        ).fetchone()
        done["unchanged" if row is None else "added"] += 1
    return done


def run_import(
    conn: Any,
    src: Source,
    overrides: dict[str, str] | None = None,
    node_rooms: dict[str, list[str]] | None = None,
    *,
    list_people: bool = False,
) -> dict[str, Any]:
    """Write the carried data through ``conn`` (not committed) and report counts.

    ``node_rooms`` is the node's rooms, name to ids (``culture_chat.db.irclens_source.map_rooms``
    says what it is for); the caller learns it from the running node. The report has no address
    unless ``list_people`` is true.
    """
    channels = {r for _e, kind, r, _l in src.grants if kind == "channel"}
    rooms, problems = map_rooms(channels, overrides or {}, node_rooms)
    report: dict[str, Any] = {
        "people": _write_people(conn, src),
        "grants": _write_grants(conn, src, rooms),
        "consents": _write_consents(conn, src),
        "rooms": {"mapped": dict(sorted(rooms.items())), **problems},
        "not_carried": {
            "ip_only_bans": src.ip_only_bans,
            "deletion_records": src.deletions,
            **src.notes,
        },
    }
    report["grants"]["absent_from_source"] = grants_absent_from_source(conn, src, rooms)
    if list_people:
        report["people_list"] = [
            {"email": email, "state": p["state"]} for email, p in sorted(src.people.items())
        ]
    return report


def grants_absent_from_source(conn: Any, src: Source, rooms: dict[str, str]) -> int:
    """Grants of imported people that the copy no longer has (kept; the operator revokes them)."""
    have = {
        (e, rooms[r])
        for e, k, r, lv in src.grants
        if k == "channel" and lv in WRITE_LEVELS and r in rooms
    }
    rows = conn.execute("SELECT email, room FROM grants").fetchall()
    return sum(1 for e, r in rows if e in src.people and (e, r) not in have)
