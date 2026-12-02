"""The node's read of people and grants (``culture_chat/db/registry.py``), on a real Postgres."""

from __future__ import annotations

import socket

import pytest

from culture_chat.db import DatabaseError
from culture_chat.db.registry import RegistryReader
from tests.person_support import ANN, BEN, add_person

ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"


def test_it_reads_every_person_and_grant_in_one_snapshot(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN, rooms=(ROOM,))
    add_person(pg_conn, BEN, state="invited")
    reader = RegistryReader(pg_dsn)
    try:
        assert sorted(reader()) == [(ANN, "approved", ROOM, "write"), (BEN, "invited", None, None)]
        pg_conn.execute("DELETE FROM grants")
        assert sorted(reader()) == [(ANN, "approved", None, None), (BEN, "invited", None, None)]
    finally:
        reader.close()


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_failure_names_neither_the_password_nor_the_address() -> None:
    marker = "-".join(("do", "not", "print", "this"))  # stands in for a password
    dsn = f"postgresql://chat:{marker}@127.0.0.1:{_closed_port()}/chat"
    reader = RegistryReader(dsn)
    with pytest.raises(DatabaseError) as caught:
        reader()
    text = str(caught.value)
    assert marker not in text
    assert "postgresql://" not in text


def test_a_lost_connection_is_reopened_on_the_next_read(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    reader = RegistryReader(pg_dsn)
    try:
        assert reader() == [(ANN, "approved", None, None)]
        pid = reader._conn.info.backend_pid
        pg_conn.execute("SELECT pg_terminate_backend(%s)", (pid,))  # the server drops it
        with pytest.raises(DatabaseError):
            reader()
        assert reader() == [(ANN, "approved", None, None)]
    finally:
        reader.close()
