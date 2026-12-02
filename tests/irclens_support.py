"""A synthetic irc-lens database: the same tables, invented people (example.com only).

The DDL is the shape read from irc-lens' ``access_store.py`` and ``guest_store.py``. The
invented data has exactly four people who may not sign in at irc-lens: two removed, one
banned who is still ``approved`` in ``users``, and one who appears only in ``bans``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE users (email TEXT PRIMARY KEY, role TEXT NOT NULL, state TEXT NOT NULL,
    nickname TEXT);
CREATE TABLE grants (email TEXT NOT NULL, resource_kind TEXT NOT NULL, resource TEXT NOT NULL,
    level TEXT NOT NULL, PRIMARY KEY (email, resource_kind, resource));
CREATE TABLE consents (email TEXT NOT NULL, ip TEXT NOT NULL, tos_version TEXT NOT NULL,
    privacy_version TEXT NOT NULL, ts INTEGER NOT NULL, train INTEGER NOT NULL DEFAULT 0,
    agent_nick TEXT);
CREATE TABLE bans (email TEXT, ip TEXT, reason TEXT, ts INTEGER NOT NULL);
CREATE TABLE deletions (email TEXT NOT NULL, ts INTEGER NOT NULL, removed INTEGER NOT NULL);
CREATE TABLE passwords (email TEXT PRIMARY KEY, hash TEXT NOT NULL);
"""

#: Planted in ``passwords``: it must never appear in the registry nor be selected.
PLANTED_HASH = "planted-stand-in-hash-0001"


def addr(name: str) -> str:
    return f"{name}@example.com"


APPROVED = ("ann", "ben", "cat", "dan", "eve")  # ann is an admin
INVITED = ("fay",)
REMOVED = ("gus", "hal")
BANNED_USER = "ivy"  # approved in users, banned in bans
BANNED_ONLY = "jon"  # only in bans
BARRED = tuple(addr(n) for n in (*REMOVED, BANNED_USER, BANNED_ONLY))
PEOPLE_TOTAL = len(APPROVED) + len(INVITED) + len(REMOVED) + 2


#: Every channel the grants of the synthetic copy name.
CHANNELS = ("#Ops", "#general", "#bad name", "#Dev", "#dev")


def build(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    users = [(addr(n), "admin" if n == "ann" else "member", "approved", n) for n in APPROVED]
    users += [(addr(n), "member", "invited", None) for n in INVITED]
    users += [(addr(n), "member", "removed", n) for n in REMOVED]
    users += [(addr(BANNED_USER), "member", "approved", BANNED_USER)]
    con.executemany("INSERT INTO users VALUES (?,?,?,?)", users)
    grants = [
        (addr("ben"), "channel", "#Ops", "write"),
        (addr("ben"), "channel", "#general", "ask"),
        (addr("cat"), "channel", "#general", "read"),  # read only: not carried
        (addr("dan"), "channel", "#bad name", "write"),  # unmappable
        (addr("eve"), "channel", "#Dev", "write"),  # conflicts with #dev
        (addr("eve"), "channel", "#dev", "write"),
        (addr("eve"), "library_tag", "tag1", "read"),  # not a channel grant
        (addr(BANNED_USER), "channel", "#general", "write"),
        (addr("gus"), "channel", "#general", "write"),
        (addr("nobody"), "channel", "#general", "write"),  # no such person
    ]
    con.executemany("INSERT INTO grants VALUES (?,?,?,?)", grants)
    con.executemany(
        "INSERT INTO consents VALUES (?,?,?,?,?,?,?)",
        [
            (addr("ben"), "192.0.2.1", "tos-1", "pv-1", 1700000000, 1, "thor-pa_-ben"),
            (addr("ben"), "192.0.2.1", "tos-2", "pv-2", 1700100000, 0, None),
            (addr("cat"), "192.0.2.2", "tos-1", "pv-1", 1700000500, 0, None),
            (addr("guest"), "192.0.2.3", "tos-1", "pv-1", 1700000900, 0, None),
        ],
    )
    con.executemany(
        "INSERT INTO bans VALUES (?,?,?,?)",
        [
            (addr(BANNED_USER), None, "abuse", 1700000000),
            (addr(BANNED_ONLY), None, "abuse", 1700000001),
            (None, "192.0.2.99", "abuse", 1700000002),
        ],
    )
    con.execute("INSERT INTO deletions VALUES ('0123abcd', 1700000003, 1)")
    con.executemany(
        "INSERT INTO passwords VALUES (?,?)",
        [(addr(n), PLANTED_HASH) for n in ("ann", "ben", "gus")],
    )
    con.commit()
    con.close()
    return path
