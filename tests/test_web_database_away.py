"""The web program while Postgres is away, and when it is back.

Seen on a real node: with Postgres stopped a new sign-in waited 10 seconds for the pool and was
answered ``500 internal``, and after Postgres came back the program needed 20 to 55 seconds
before it answered a person again. Now a request the database does not answer is told so at
once (``503 database_unavailable``, a page a person can read for a page), the browser session
is kept, and the first request after the database is back is answered.

The web program reaches Postgres through :class:`~tests.person_support.PgProxy`; the node does
not, so only the web program's own database use is under test. Times are measured around the
blocking call; nothing waits on a sleep.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from culture_chat.db import Unavailable, connect
from culture_chat.db.connect import QuickPool, open_pool
from culture_chat.web.app import database_refusal
from tests.db_roles_support import WEB_ROLE, login_as
from tests.page_support import page
from tests.person_support import ANN, PgProxy, add_person, person_node, upstream_of
from tests.web_support import WEB, call, running_web, sign_in, web_env

#: Seconds within which a request is refused while the database is away. The program allows
#: itself about 4 (a 2-second wait for the pool, then one connection attempt of at most 2);
#: before, it took 10 and more.
SOON = 6.0
#: Seconds the proxy holds each chunk when the database is frozen: longer than any test.
FROZEN = 120.0


@contextmanager
def away_rig(pg_conn, pg_dsn) -> Iterator[tuple]:
    add_person(pg_conn, ANN)
    proxy = PgProxy(*upstream_of(pg_dsn))
    try:
        with (
            person_node(pg_dsn, ("thor-alice", "thor-bob", WEB)) as node,
            login_as(pg_dsn, pg_dsn, WEB_ROLE) as web_dsn,
            running_web(node.socket, web_env(node, proxy.dsn(web_dsn))) as web,
        ):
            yield web, proxy
    finally:
        proxy.stop()


def _timed(fn, *args, **kw) -> tuple[float, object]:
    start = time.monotonic()
    answer = fn(*args, **kw)
    return time.monotonic() - start, answer


def test_a_request_is_refused_at_once_while_the_database_is_away(pg_conn, pg_dsn) -> None:
    with away_rig(pg_conn, pg_dsn) as (web, proxy):
        cookie = sign_in(web, ANN)
        proxy.stop()
        took, resp = _timed(call, web, "GET", "/api/rooms", ANN, cookie)
        assert resp.status == 503
        assert json.loads(resp.body)["error"] == "database_unavailable"
        assert resp.all("Retry-After") == ["5"]
        assert resp.all("Set-Cookie") == []  # the browser session is not ended over it
        assert took < SOON
        # a page says so in words, and a sign-in is refused the same way, not with 500
        took, shown = _timed(page, web, "/", ANN, cookie)
        assert shown.status == 503
        assert b"The chat&#x27;s database did not answer. Try again in a moment." in shown.body
        assert took < SOON
        took, refused = _timed(call, web, "POST", "/api/session", ANN)
        assert refused.status == 503
        assert json.loads(refused.body)["error"] == "database_unavailable"
        assert took < SOON


def test_the_first_request_after_the_database_is_back_is_answered(pg_conn, pg_dsn) -> None:
    with away_rig(pg_conn, pg_dsn) as (web, proxy):
        cookie = sign_in(web, ANN)
        proxy.stop()
        assert call(web, "GET", "/api/rooms", ANN, cookie).status == 503
        proxy.back()
        took, resp = _timed(call, web, "GET", "/api/rooms", ANN, cookie)
        assert resp.status == 200, resp.body  # the same cookie: the session was kept
        assert took < SOON
        assert call(web, "GET", "/api/me", ANN, cookie).status == 200


def _pool(proxy: PgProxy, pg_dsn: str, most: int = 2):
    return open_pool(proxy.dsn(pg_dsn), min_size=1, max_size=most, check=False)


def test_the_quick_pool_goes_past_a_pool_that_has_no_connection(pg_dsn) -> None:
    proxy = PgProxy(*upstream_of(pg_dsn))
    pool = QuickPool(proxy.dsn(pg_dsn), _pool(proxy, pg_dsn), 0.5)
    try:
        with pool.connection() as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
        assert pool.away is False
        proxy.stop()
        entering = pool.connection()
        with pytest.raises(Unavailable) as refused:
            entering.__enter__()
        assert str(refused.value) == "the chat database did not answer"  # no address in it
        assert pool.away is True
        proxy.back()
        with pool.connection() as conn:  # the pool may still be without one: answered anyway
            assert conn.execute("SELECT 2").fetchone() == (2,)
    finally:
        pool.close()
        proxy.stop()


def _ask_after_the_stop(pool: QuickPool, proxy: PgProxy) -> None:
    with pool.connection() as conn:
        proxy.stop()
        conn.execute("SELECT 1")


def test_a_statement_the_database_drops_is_unavailable_not_a_fault(pg_dsn) -> None:
    proxy = PgProxy(*upstream_of(pg_dsn))
    pool = QuickPool(proxy.dsn(pg_dsn), _pool(proxy, pg_dsn), 0.5)
    try:
        with pytest.raises(Unavailable):
            _ask_after_the_stop(pool, proxy)
    finally:
        pool.close()


def test_the_refusal_is_json_for_the_api_and_a_page_otherwise() -> None:
    api = database_refusal("/api/rooms")
    assert api.status == 503
    assert json.loads(api.body)["error"] == "database_unavailable"
    assert ("Retry-After", "5") in api.headers
    shown = database_refusal("/room")
    assert shown.status == 503
    assert ("Retry-After", "5") in shown.headers
    assert b"database did not answer" in shown.body


@pytest.fixture
def short_deadlines(monkeypatch) -> None:
    monkeypatch.setattr(connect, "CHECK_DEADLINE", 0.5)
    monkeypatch.setattr(connect, "WORK_DEADLINE", 1.0)


def _enter(pool: QuickPool) -> None:
    with pool.connection() as conn:
        conn.execute("SELECT 1")


def test_a_database_that_keeps_its_sockets_open_and_says_nothing_holds_no_request(
    pg_dsn, short_deadlines
) -> None:
    """Frozen, not gone: the proxy holds every chunk for longer than the test runs. Before, the
    pool's own check and a statement in flight waited with no deadline."""
    proxy = PgProxy(*upstream_of(pg_dsn))
    pool = QuickPool(proxy.dsn(pg_dsn), _pool(proxy, pg_dsn), 0.5)
    try:
        _enter(pool)
        proxy.hold = FROZEN
        start = time.monotonic()
        with pytest.raises(Unavailable):
            _enter(pool)  # the pooled connection fails its check, the one past the pool too
        first = time.monotonic() - start
        assert pool.away is True
        start = time.monotonic()
        with pytest.raises(Unavailable):
            _enter(pool)  # away: the pool is not asked
        assert first < 0.5 + connect.DIRECT_TIMEOUT + 3
        assert time.monotonic() - start < connect.DIRECT_TIMEOUT + 3
    finally:
        proxy.stop()
        pool.close()


def _freeze_then_ask(pool: QuickPool, proxy: PgProxy) -> None:
    with pool.connection() as conn:
        conn.execute("SELECT 1")
        proxy.hold = FROZEN
        conn.execute("SELECT 2")


def test_a_statement_a_frozen_database_never_answers_is_cut_at_the_deadline(
    pg_dsn, short_deadlines
) -> None:
    proxy = PgProxy(*upstream_of(pg_dsn))
    pool = QuickPool(proxy.dsn(pg_dsn), _pool(proxy, pg_dsn), 0.5)
    try:
        start = time.monotonic()
        with pytest.raises(Unavailable):
            _freeze_then_ask(pool, proxy)
        assert time.monotonic() - start < 1.0 + 3
    finally:
        proxy.stop()
        pool.close()


def _hold_all(pool: QuickPool, depth: int) -> int:
    """Hold ``depth`` connections at once; how many were held when one more was refused."""
    if depth == 0:
        return 0
    try:
        with pool.connection() as conn:
            conn.execute("SELECT 1")
            return 1 + _hold_all(pool, depth - 1)
    except Unavailable:
        return 0


def test_a_pool_that_is_only_busy_opens_a_bounded_number_of_connections_past_it(pg_dsn) -> None:
    proxy = PgProxy(*upstream_of(pg_dsn))
    pool = QuickPool(proxy.dsn(pg_dsn), _pool(proxy, pg_dsn, most=1), 0.2)
    try:
        # the pool's one connection, then DIRECT_MOST past it, then a refusal
        assert _hold_all(pool, 6) == 1 + connect.DIRECT_MOST
        assert pool.away is False  # busy is not away: the next request asks the pool again
        _enter(pool)
    finally:
        pool.close()
        proxy.stop()


def _time_out_a_statement(pool: QuickPool) -> None:
    with pool.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 100")
        conn.execute("SELECT pg_sleep(2)")


def test_a_statement_the_database_refused_is_not_called_an_outage(pg_dsn) -> None:
    proxy = PgProxy(*upstream_of(pg_dsn))
    pool = QuickPool(proxy.dsn(pg_dsn), _pool(proxy, pg_dsn), 0.5)
    try:
        with pytest.raises(connect.DriverError) as raised:
            _time_out_a_statement(pool)
        assert "statement timeout" in str(raised.value)
        assert pool.away is False
        _enter(pool)  # the connection lived: it serves the next request
    finally:
        pool.close()
        proxy.stop()


def test_stop_and_back_with_nothing_in_between(pg_dsn) -> None:
    """The proxy itself: ``back`` binds the same port also when nobody connected meanwhile."""
    proxy = PgProxy(*upstream_of(pg_dsn))
    try:
        proxy.stop()
        proxy.back()
        with connect.connect(proxy.dsn(pg_dsn)) as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
    finally:
        proxy.stop()


def test_a_frozen_database_is_answered_503_by_the_web_program(pg_conn, pg_dsn) -> None:
    with away_rig(pg_conn, pg_dsn) as (web, proxy):
        cookie = sign_in(web, ANN)
        proxy.hold = FROZEN
        took, resp = _timed(call, web, "GET", "/api/rooms", ANN, cookie)
        assert resp.status == 503
        assert json.loads(resp.body)["error"] == "database_unavailable"
        assert took < connect.CHECK_DEADLINE + connect.DIRECT_TIMEOUT + 4


def test_a_sign_in_the_database_cannot_finish_leaves_the_old_session(pg_conn, pg_dsn) -> None:
    with away_rig(pg_conn, pg_dsn) as (web, proxy):
        cookie = sign_in(web, ANN)
        proxy.stop()
        assert call(web, "POST", "/api/session", ANN, cookie).status == 503
        proxy.back()
        assert call(web, "GET", "/api/me", ANN, cookie).status == 200
