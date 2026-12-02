"""Import edges: the hash under other letter case, ban-only addresses, duplicate grants."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from culture_chat.db import irclens_source as isrc
from culture_chat.db import people_import as imp
from tests import irclens_support as lens
from tests.test_people_import import _import, _read_all


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    return lens.build(tmp_path / "irc-lens-copy.sqlite")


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
    con.execute(
        "INSERT INTO consents VALUES (?, '192.0.2.5', 'tos-1', 'pv-1', 1700000700, 0, NULL)",
        (lens.addr(lens.BANNED_ONLY),),
    )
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
