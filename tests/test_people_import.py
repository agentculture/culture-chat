"""The import of people from an irc-lens copy: counts, states, hashes, idempotence, rooms."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from culture_chat.client import ChatError
from culture_chat.db import irclens_source as isrc
from culture_chat.db import people_import as imp
from tests import irclens_support as lens
from tests.person_support import open_person, person_node
from tests.test_person_session import _refused


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    return lens.build(tmp_path / "irc-lens-copy.sqlite")


#: The rooms the node holds, name to the ids of the rooms of that name (the ``rooms`` query).
OPS, GENERAL = "thor.E1.7", "thor.E1.8"
READ, WRITE = "read", "write"
NODE_ROOMS = {"ops": ["thor.E1.7"], "general": ["thor.E1.8"]}


def _import(
    dsn: str, path: Path, *, dry: bool = False, overrides=None, listed=False, rooms=NODE_ROOMS
) -> dict:
    import psycopg

    src = isrc.read_source(isrc.open_source(path))
    with psycopg.connect(dsn) as conn:
        report = imp.run_import(conn, src, overrides, rooms, list_people=listed)
        (conn.rollback if dry else conn.commit)()
    return report


def _registry(dsn: str) -> dict:
    import psycopg

    with psycopg.connect(dsn) as conn:
        return imp.registry_counts(conn)


def test_the_source_counts_are_known_before_the_import_runs(copy: Path, pg_conn, pg_dsn) -> None:
    before = imp.source_counts(isrc.read_source(isrc.open_source(copy)))
    assert before["people"] == {
        "approved": 5,
        "invited": 1,
        "removed": 2,
        "banned": 2,
        "deleted": 0,
    }
    assert before["people_total"] == lens.PEOPLE_TOTAL
    assert before["grants"] == 10
    assert before["consents"] == 4
    assert before["ip_only_bans"] == 1
    assert _registry(pg_dsn)["people_total"] == 0  # and the registry is still empty


def test_counts_of_people_and_grants_match_before_and_after(copy: Path, pg_conn, pg_dsn) -> None:
    before = imp.source_counts(isrc.read_source(isrc.open_source(copy)))
    report = _import(pg_dsn, copy)
    after = _registry(pg_dsn)
    assert after["people"] == before["people"]
    assert after["people_total"] == before["people_total"] == report["people"]["added"]
    carried = report["grants"]["added"]
    assert after["grants"] == carried == 5  # a read grant is carried too, as read
    assert carried + report["grants"]["not_carried"] == before["grants"]
    assert report["grants"]["not_carried_by_reason"] == {
        "not_a_channel_grant": 1,
        "person_not_in_users": 1,
        "room_not_mapped": 3,
    }
    assert after["consents"] == 3
    assert report["consents"]["not_carried"] == 1


def _levels(pg_conn) -> dict[tuple[str, str], str]:
    rows = pg_conn.execute("SELECT email, room, level FROM grants").fetchall()
    return {(email, room): level for email, room, level in rows}


def test_read_is_carried_as_read_and_write_and_ask_as_write(copy: Path, pg_conn, pg_dsn) -> None:
    report = _import(pg_dsn, copy)
    assert _levels(pg_conn) == {
        (lens.addr("ben"), OPS): WRITE,
        (lens.addr("ben"), GENERAL): WRITE,  # ask
        (lens.addr("cat"), GENERAL): READ,
        (lens.addr(lens.BANNED_USER), GENERAL): WRITE,
        (lens.addr("gus"), GENERAL): WRITE,
    }
    assert report["grants"]["carried_by_level"] == {READ: 1, WRITE: 4}
    assert "read_only_or_unknown_level" not in report["grants"]["not_carried_by_reason"]


def test_a_changed_level_in_the_source_is_applied_on_the_next_run(
    copy: Path, pg_conn, pg_dsn
) -> None:
    _import(pg_dsn, copy)
    con = sqlite3.connect(copy)
    con.execute(
        "UPDATE grants SET level='read' WHERE email=? AND resource='#Ops'", (lens.addr("ben"),)
    )
    con.execute(
        "UPDATE grants SET level='ask' WHERE email=? AND resource='#general'", (lens.addr("cat"),)
    )
    con.commit()
    again = _import(pg_dsn, copy)
    assert again["grants"]["updated"] == 2
    assert again["grants"]["added"] == 0
    assert _levels(pg_conn)[(lens.addr("ben"), OPS)] == READ
    assert _levels(pg_conn)[(lens.addr("cat"), GENERAL)] == WRITE
    assert _import(pg_dsn, copy)["grants"]["updated"] == 0


def test_two_channels_for_one_room_carry_the_higher_level(copy: Path, pg_conn, pg_dsn) -> None:
    con = sqlite3.connect(copy)
    con.execute(
        "INSERT INTO grants VALUES (?, 'channel', '#Ops', 'read')", (lens.addr("cat"),)
    )  # cat reads #Ops and #general, which the file below maps to one room
    con.commit()
    both = {"#Ops": GENERAL, "#general": GENERAL}
    _import(pg_dsn, copy, overrides=both)
    assert _levels(pg_conn)[(lens.addr("cat"), GENERAL)] == READ
    con.execute(
        "UPDATE grants SET level='write' WHERE email=? AND resource='#Ops'", (lens.addr("cat"),)
    )
    con.commit()
    _import(pg_dsn, copy, overrides=both)
    assert _levels(pg_conn)[(lens.addr("cat"), GENERAL)] == WRITE


def test_an_unknown_level_is_carried_as_read_and_counted(copy: Path, pg_conn, pg_dsn) -> None:
    con = sqlite3.connect(copy)
    con.execute("UPDATE grants SET level='owner' WHERE email=?", (lens.addr("gus"),))
    con.commit()
    report = _import(pg_dsn, copy)
    assert _levels(pg_conn)[(lens.addr("gus"), GENERAL)] == READ
    assert report["grants"]["unknown_level_carried_as_read"] == 1


def test_the_four_barred_people_cannot_sign_in_and_the_others_can(copy: Path, pg_conn, pg_dsn):
    _import(pg_dsn, copy)
    assert len(lens.BARRED) == 4
    with person_node(pg_dsn) as node:
        for email in lens.BARRED:
            assert isinstance(_refused(node, email), ChatError), email
        with open_person(node, lens.addr("ann")) as ann:
            assert ann.welcome["participant"]["email"] == lens.addr("ann")
        with open_person(node, lens.addr("eve")):
            pass
        assert _refused(node, lens.addr("fay")).code == "suspended"  # invited: not yet


def test_a_banned_person_who_is_approved_in_users_is_banned(copy: Path, pg_conn, pg_dsn) -> None:
    _import(pg_dsn, copy)
    states = dict(pg_conn.execute("SELECT email, state FROM people").fetchall())
    assert states[lens.addr(lens.BANNED_USER)] == "banned"
    assert states[lens.addr(lens.BANNED_ONLY)] == "banned"
    assert states[lens.addr("gus")] == "removed"


def _read_all(con: sqlite3.Connection, sql: str) -> list:
    return con.execute(sql).fetchall()


def test_no_password_hash_is_selected_or_reaches_postgres(copy: Path, pg_conn, pg_dsn) -> None:
    for sql in isrc.QUERIES.values():
        assert "passwords" not in sql
        assert "hash" not in sql
        assert "*" not in sql.replace("(*)", "")
    con = isrc.open_source(copy)
    with pytest.raises(sqlite3.DatabaseError):  # the connection itself refuses the read
        _read_all(con, "SELECT hash FROM passwords")
    with pytest.raises(sqlite3.DatabaseError):
        _read_all(con, "SELECT * FROM passwords")
    assert con.execute("SELECT count(*) FROM passwords").fetchone()[0] == 3  # not the hash
    reads = []
    watcher = isrc.open_source(copy)
    watcher.set_authorizer(
        lambda a, t, c, *_: (reads.append((t, c)) if a == sqlite3.SQLITE_READ else None) or 0
    )
    isrc.read_source(watcher)
    assert ("passwords", "hash") not in reads
    assert not any(t == "passwords" for t, _ in reads)
    assert ("consents", "ip") not in reads
    assert ("bans", "reason") not in reads
    _import(pg_dsn, copy)
    for table in ("people", "grants", "consents", "web_sessions"):
        rows = pg_conn.execute(f"SELECT t::text FROM {table} t").fetchall()
        assert lens.PLANTED_HASH not in json.dumps(rows), table


def test_a_second_import_changes_nothing(copy: Path, pg_conn, pg_dsn) -> None:
    _import(pg_dsn, copy)
    snapshot = pg_conn.execute(
        "SELECT p.email, p.state, p.updated_at, g.room, g.level FROM people p "
        "LEFT JOIN grants g USING (email) ORDER BY 1, 4"
    ).fetchall()
    consents = pg_conn.execute("SELECT id FROM consents ORDER BY id").fetchall()
    again = _import(pg_dsn, copy)
    assert again["people"] == {"added": 0, "updated": 0, "unchanged": lens.PEOPLE_TOTAL}
    assert again["grants"]["added"] == 0
    assert again["grants"]["updated"] == 0
    assert again["consents"]["added"] == 0
    assert (
        snapshot
        == pg_conn.execute(
            "SELECT p.email, p.state, p.updated_at, g.room, g.level FROM people p "
            "LEFT JOIN grants g USING (email) ORDER BY 1, 4"
        ).fetchall()
    )
    assert consents == pg_conn.execute("SELECT id FROM consents ORDER BY id").fetchall()


def test_a_changed_source_state_is_applied_on_the_next_run(copy: Path, pg_conn, pg_dsn) -> None:
    _import(pg_dsn, copy)
    con = sqlite3.connect(copy)
    con.execute("UPDATE users SET state='removed' WHERE email=?", (lens.addr("dan"),))
    con.commit()
    again = _import(pg_dsn, copy)
    assert again["people"]["updated"] == 1
    got = pg_conn.execute("SELECT state FROM people WHERE email=%s", (lens.addr("dan"),))
    assert got.fetchone()[0] == "removed"


def test_a_dry_run_writes_nothing_and_reports_the_same_counts(copy: Path, pg_conn, pg_dsn) -> None:
    dry = _import(pg_dsn, copy, dry=True)
    assert _registry(pg_dsn)["people_total"] == 0
    real = _import(pg_dsn, copy)
    assert dry == real


def test_a_failure_in_the_middle_leaves_nothing(copy: Path, pg_conn, pg_dsn) -> None:
    import psycopg

    src = isrc.read_source(isrc.open_source(copy))
    src.consents.append((lens.addr("ben"), "t", "p", 1, False))
    src.consents.append((lens.addr("ben"), None, "p", 1, False))  # NOT NULL violated
    with psycopg.connect(pg_dsn) as conn:
        with pytest.raises(psycopg.errors.NotNullViolation):
            imp.run_import(conn, src)
    assert _registry(pg_dsn)["people_total"] == 0


def test_the_report_has_no_address_unless_the_list_is_asked_for(copy: Path, pg_conn, pg_dsn):
    plain = _import(pg_dsn, copy)
    assert "example.com" not in json.dumps(plain)
    assert "@" not in json.dumps(plain)
    listed = _import(pg_dsn, copy, listed=True)
    assert lens.addr("ann") in json.dumps(listed["people_list"])


def test_rooms_map_by_the_protocol_rule_to_the_nodes_room_ids_and_a_file_overrides_it() -> None:
    channels = {"#Ops", "#general", "#bad name", "#Dev", "#dev", "#Ghost", "#twice"}
    node = {"ops": ["thor.E1.7"], "general": ["thor.E1.8"], "twice": ["thor.E1.1", "thor.E2.4"]}
    mapped, problems = isrc.map_rooms(channels, {}, node)
    assert mapped == {"#Ops": "thor.E1.7", "#general": "thor.E1.8"}  # ids, never names
    assert problems == {
        "unmappable": ["#bad name"],
        "conflicts": [["#Dev", "#dev"]],
        "no_room": ["ghost"],  # room names, so the operator can create the room
        "ambiguous": ["twice"],
    }
    over, problems = isrc.map_rooms({"#bad name", "#Ops"}, {"#bad name": "id-as-written"}, {})
    assert over == {"#bad name": "id-as-written"}  # an override is written verbatim
    assert problems["no_room"] == ["ops"]


def test_a_mapping_file_decides_the_room_value_of_a_grant(copy: Path, pg_conn, pg_dsn, tmp_path):
    mapping = tmp_path / "rooms.json"
    mapping.write_text(json.dumps({"#Ops": "thor.1.7", "#dan": "x"}), encoding="utf-8")
    _import(pg_dsn, copy, overrides=isrc.load_room_map(mapping))
    rooms = {
        r[0] for r in pg_conn.execute("SELECT room FROM grants WHERE email=%s", (lens.addr("ben"),))
    }
    assert rooms == {"thor.1.7", "thor.E1.8"}  # the file's id verbatim; #general by the node
    mapping.write_text("[1]", encoding="utf-8")
    with pytest.raises(isrc.SourceError):
        isrc.load_room_map(mapping)


def test_a_grant_for_a_room_the_node_lacks_is_listed_and_a_later_run_carries_it(
    copy: Path, pg_conn, pg_dsn
) -> None:
    first = _import(pg_dsn, copy, rooms={"general": ["thor.E1.8"]})  # no room "ops" yet
    assert first["rooms"]["no_room"] == ["ops"]
    assert first["grants"]["not_carried_by_reason"]["room_not_mapped"] == 4
    assert first["grants"]["added"] == 4
    assert "@" not in json.dumps(first)
    second = _import(pg_dsn, copy)  # the operator created the room and ran it again
    assert second["rooms"]["no_room"] == []
    assert second["grants"]["added"] == 1
    assert _registry(pg_dsn)["grants"] == 5
    third = _import(pg_dsn, copy)
    assert third["grants"]["added"] == 0
    assert third["grants"]["unchanged"] == 5


def test_a_room_name_held_by_two_rooms_is_not_carried(copy: Path, pg_conn, pg_dsn) -> None:
    report = _import(pg_dsn, copy, rooms={"ops": ["thor.E1.7", "thor.E2.9"], "general": ["g"]})
    assert report["rooms"]["ambiguous"] == ["ops"]
    assert report["rooms"]["no_room"] == []
    ids = {r[0] for r in pg_conn.execute("SELECT room FROM grants")}
    assert ids == {"g"}  # no name and no guess reaches grants.room


def test_an_unreadable_copy_is_an_error_not_a_traceback(tmp_path: Path) -> None:
    with pytest.raises(isrc.SourceError):
        isrc.open_source(tmp_path / "missing.sqlite")
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"not a database at all" * 20)
    with pytest.raises(isrc.SourceError):
        isrc.read_source(isrc.open_source(junk))


def _cli(dsn: str, *args: str, env_extra: dict | None = None):
    import os

    env = {**os.environ, "CULTURE_CHAT_PG_DSN": dsn, **(env_extra or {})}
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def test_the_cli_counts_then_imports_then_counts_again(
    copy: Path, pg_conn, pg_dsn, tmp_path
) -> None:
    every = {c: f"thor.E1.{n}" for n, c in enumerate(lens.CHANNELS)}  # no node is asked then
    mapping = tmp_path / "every-room.json"
    mapping.write_text(json.dumps(every), encoding="utf-8")
    room_map = ("--room-map", str(mapping))
    before = _cli(pg_dsn, "people", "counts", "--from", str(copy), "--json")
    assert before.returncode == 0, before.stderr
    first = json.loads(before.stdout)
    assert first["source"]["people_total"] == lens.PEOPLE_TOTAL
    assert first["registry"]["people_total"] == 0
    dry = _cli(pg_dsn, "people", "import", "--from", str(copy), "--dry-run", "--json", *room_map)
    assert dry.returncode == 0
    assert json.loads(dry.stdout)["dry_run"] is True
    assert "@" not in dry.stdout
    done = _cli(pg_dsn, "people", "import", "--from", str(copy), "--json", *room_map)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["dry_run"] is False
    after = json.loads(_cli(pg_dsn, "people", "counts", "--from", str(copy), "--json").stdout)
    assert after["registry"]["people"] == after["source"]["people"]
    text = _cli(pg_dsn, "people", "import", "--from", str(copy), *room_map)
    assert "@" not in text.stdout
    assert "@" not in text.stderr


def test_the_cli_needs_the_database_and_the_copy(copy: Path) -> None:
    import os

    env = {k: v for k, v in os.environ.items() if k != "CULTURE_CHAT_PG_DSN"}
    done = subprocess.run(
        [sys.executable, "-m", "culture_chat", "people", "counts", "--from", str(copy)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.returncode == 2
    assert "CULTURE_CHAT_PG_DSN" in done.stderr
    assert "Traceback" not in done.stderr


def test_the_hash_is_denied_when_the_copy_declares_other_letter_case(tmp_path: Path) -> None:
    path = tmp_path / "mixed-case.sqlite"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE Passwords (email TEXT, Hash TEXT)")
    raw.execute("INSERT INTO Passwords VALUES ('a', ?)", (lens.PLANTED_HASH,))
    raw.execute("CREATE VIEW seen AS SELECT email, Hash AS h FROM Passwords")
    raw.commit()
    raw.close()
    con = isrc.open_source(path)
    for sql in ("SELECT Hash FROM Passwords", "SELECT hash FROM passwords", "SELECT h FROM seen"):
        with pytest.raises(sqlite3.DatabaseError):
            _read_all(con, sql)
    assert con.execute("SELECT count(*) FROM Passwords").fetchone()[0] == 1


def test_a_ban_only_address_carries_no_grant_or_consent_and_duplicates_are_counted(
    copy: Path, pg_conn, pg_dsn
) -> None:
    con = sqlite3.connect(copy)
    con.execute("INSERT INTO grants VALUES (?, 'channel', '#general', 'write')",
                (lens.addr(lens.BANNED_ONLY),))  # fmt: skip
    con.execute("INSERT INTO grants VALUES (?, 'channel', '#Ops', 'read')",
                (lens.addr("ben").upper().replace("EXAMPLE.COM", "example.com"),))  # fmt: skip
    con.execute("INSERT INTO consents VALUES (?, '192.0.2.5', 'tos-1', 'pv-1', 1700000700, 0, NULL)",
                (lens.addr(lens.BANNED_ONLY),))  # fmt: skip
    con.commit()
    con.close()
    before = imp.source_counts(isrc.read_source(isrc.open_source(copy)))
    report = _import(pg_dsn, copy)
    grants = report["grants"]
    assert grants["added"] + grants["not_carried"] == before["grants"] == 12
    reasons = grants["not_carried_by_reason"]
    assert reasons["person_not_in_users"] == 2  # nobody, and the address only in bans
    assert reasons["duplicate_after_normalising"] == 1  # BEN@ and ben@ are one grant
    assert report["consents"]["not_carried"] == 2  # the guest and the address only in bans
    emails = {r[0] for r in pg_conn.execute("SELECT email FROM grants")}
    assert lens.addr(lens.BANNED_ONLY) not in emails
    consents = {r[0] for r in pg_conn.execute("SELECT email FROM consents")}
    assert lens.addr(lens.BANNED_ONLY) not in consents
