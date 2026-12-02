"""The node's write of a creator's grant (``GrantWriter``) and its timeouts, on a real Postgres.

The write lands only while the person is approved; a refusal that would repeat (an integrity
error) is raised as ``GrantRefused``, which the node does not retry; and both of the node's
kept connections carry a statement and a lock timeout, so a write that would hang fails.
"""

from __future__ import annotations

import asyncio
import time

import psycopg
import pytest

from culture_chat.db import DatabaseError
from culture_chat.db import connect as connect_mod
from culture_chat.db.registry import GrantRefused, GrantWriter, RegistryReader
from culture_chat.server.registry import Registry
from tests.person_support import ANN, add_person

ROOM = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"


def _grants(conn) -> list[tuple]:
    return conn.execute("SELECT email, room, level FROM grants").fetchall()


def test_the_creators_grant_is_written_at_write(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    writer = GrantWriter(pg_dsn)
    try:
        writer(ANN.upper(), ROOM)
        writer(ANN, ROOM)  # a retry finds the row and changes nothing
    finally:
        writer.close()
    assert _grants(pg_conn) == [(ANN, ROOM, "write")]


@pytest.mark.parametrize("state", ["banned", "removed", None])
def test_no_grant_lands_for_a_person_not_approved_or_gone(pg_conn, pg_dsn, state) -> None:
    if state is not None:
        add_person(pg_conn, ANN, state=state)
    writer = GrantWriter(pg_dsn)
    try:
        writer(ANN, ROOM)  # not an error: the node's next read settles it
    finally:
        writer.close()
    assert _grants(pg_conn) == []


def test_an_integrity_error_is_a_refusal_for_good(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    writer = GrantWriter(pg_dsn)
    try:
        with pytest.raises(GrantRefused) as caught:
            writer(ANN, None)  # a room the schema refuses
    finally:
        writer.close()
    assert caught.value.permanent is True


def test_a_lost_connection_is_not_a_refusal_for_good(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    writer = GrantWriter(pg_dsn)
    try:
        writer(ANN, ROOM)
        pg_conn.execute("SELECT pg_terminate_backend(%s)", (writer._conn.info.backend_pid,))
        with pytest.raises(DatabaseError) as caught:
            writer(ANN, ROOM + "9")
        assert not isinstance(caught.value, GrantRefused)
    finally:
        writer.close()


def test_both_kept_connections_carry_the_timeouts(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    writer, reader = GrantWriter(pg_dsn), RegistryReader(pg_dsn)
    try:
        writer(ANN, ROOM)
        reader()
        for conn in (writer._conn, reader._conn):
            assert conn.execute("SHOW statement_timeout").fetchone() == ("10s",)
            assert conn.execute("SHOW lock_timeout").fetchone() == ("5s",)
    finally:
        writer.close()
        reader.close()


def test_a_write_that_waits_for_a_lock_fails_in_time(pg_conn, pg_dsn, monkeypatch) -> None:
    monkeypatch.setattr(connect_mod, "LOCK_TIMEOUT_MS", 200)
    add_person(pg_conn, ANN)
    writer = GrantWriter(pg_dsn)
    with psycopg.connect(pg_dsn) as holder:  # a transaction that holds the table
        holder.execute("LOCK TABLE grants IN ACCESS EXCLUSIVE MODE")
        started = time.monotonic()
        try:
            with pytest.raises(DatabaseError) as caught:
                writer(ANN, ROOM)
        finally:
            writer.close()
        assert time.monotonic() - started < 5
        assert not isinstance(caught.value, GrantRefused)
        holder.rollback()


def test_delete_then_add_again_gives_no_grant_in_memory_or_in_postgres(pg_conn, pg_dsn) -> None:
    """The review's scenario, end to end: she creates a room, the operator deletes her before
    the write lands, then adds her again with no grant."""
    add_person(pg_conn, ANN)
    reader, writer = RegistryReader(pg_dsn), GrantWriter(pg_dsn)

    async def scenario() -> None:
        registry = Registry(reader, write_grant=writer, every=0.01, retry_every=0.01)
        task = asyncio.create_task(registry.run())
        try:
            assert await registry.check()
            registry.expect(ANN, ROOM)
            pg_conn.execute("DELETE FROM people WHERE email = %s", (ANN,))
            await registry.record(ANN, ROOM)
            assert await registry.check()
            add_person(pg_conn, ANN)
            assert await registry.check()
            assert not registry.may_see(ANN, ROOM)
            assert not registry.may_send(ANN, ROOM)
            await asyncio.sleep(0.1)
            assert _grants(pg_conn) == []
        finally:
            task.cancel()
            registry.close()

    try:
        asyncio.run(asyncio.wait_for(scenario(), 30))
    finally:
        reader.close()
        writer.close()
