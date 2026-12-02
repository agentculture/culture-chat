"""Sign-in by the private network proof, and the session cookie it gives.

The proof is off until the operator turns it on. When on, the web program reads the login the
proxy states, lower-cases it, and opens the person's node session; the node decides whether the
person is approved. A session is a random id in a cookie, kept in Postgres only as a hash,
refused after 7 days idle or 30 days in all, bound to the login it was made for.
"""

from __future__ import annotations

import hashlib
import time

from tests.person_support import ANN, BEN, add_person, room_with, set_state
from tests.web_support import (
    COOKIE,
    PAGE,
    call,
    cookie_of,
    running_web,
    sign_in,
    web_env,
    web_on_node,
)


def _rows(pg_conn) -> list[tuple]:
    return pg_conn.execute(
        "SELECT id_hash, email, created_at, last_seen_at, ends_at FROM web_sessions"
    ).fetchall()


def test_the_proof_is_off_until_the_operator_turns_it_on(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    from tests.person_support import person_node

    with person_node(pg_dsn) as node:
        for config in ({}, {"public_name": PAGE}, {"public_name": PAGE, "proof": None}):
            with running_web(node.socket, web_env(node, pg_dsn), config) as web:
                assert web.ready["proof"] is None
                resp = call(web, "POST", "/api/session", ANN)
                assert resp.status == 403
                assert resp.json()["error"] == "sign_in_off"
                assert resp.header("Set-Cookie") is None
                assert call(web, "GET", "/api/me", ANN).status == 403
    assert _rows(pg_conn) == []


def test_a_request_without_the_identity_header_is_refused(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with web_on_node(pg_dsn) as (_node, web, _):
        resp = call(web, "POST", "/api/session", None)
        assert resp.status == 401
        assert resp.json()["error"] == "no_identity"
        cookie = sign_in(web, ANN)
        resp = call(web, "GET", "/api/me", None, cookie)
        assert resp.status == 401
        assert resp.json()["error"] == "no_identity"
        resp = call(web, "GET", "/api/me", "", cookie)
        assert resp.status == 401


def test_only_an_approved_person_is_signed_in_and_the_login_is_lowercased(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN, state="invited")
    with web_on_node(pg_dsn) as (_node, web, _):
        for email in (BEN, "nobody@example.com", "not an address"):
            resp = call(web, "POST", "/api/session", email)
            assert resp.status in (401, 403), (email, resp.status)
            assert resp.header("Set-Cookie") is None
        assert _rows(pg_conn) == []
        cookie = sign_in(web, ANN.upper())
        me = call(web, "GET", "/api/me", ANN.upper(), cookie).json()
        assert me == {"person": ANN, "proof": "private_network"}


def test_the_cookie_is_httponly_secure_lax_and_only_its_hash_is_stored(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with web_on_node(pg_dsn) as (_node, web, _):
        resp = call(web, "POST", "/api/session", ANN)
        assert resp.status == 200
        cookie = cookie_of(resp)
        header = resp.header("Set-Cookie")
        attrs = [a.strip() for a in header.split(";")]
        assert attrs[0] == f"{COOKIE}={cookie}"
        assert len(cookie) >= 43
        assert {"HttpOnly", "Secure", "SameSite=Lax", "Path=/"} <= set(attrs)
        assert not any(a.lower().startswith("domain") for a in attrs)
        rows = _rows(pg_conn)
        assert len(rows) == 1
        id_hash, email, created, _seen, ends = rows[0]
        assert id_hash == hashlib.sha256(cookie.encode()).hexdigest()
        assert email == ANN
        assert cookie not in repr(rows)
        assert (ends - created).days == 30


def test_a_session_used_under_another_login_is_refused_and_ended(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    add_person(pg_conn, BEN)
    with web_on_node(pg_dsn) as (_node, web, _):
        cookie = sign_in(web, ANN)
        resp = call(web, "GET", "/api/me", BEN, cookie)
        assert resp.status == 401
        assert resp.json()["error"] == "wrong_person"
        assert _rows(pg_conn) == []
        assert call(web, "GET", "/api/me", ANN, cookie).status == 401


def test_a_session_idle_7_days_or_30_days_old_is_refused(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with web_on_node(pg_dsn) as (_node, web, _):
        cookie = sign_in(web, ANN)
        pg_conn.execute("UPDATE web_sessions SET last_seen_at = now() - interval '6 days 23 hours'")
        assert call(web, "GET", "/api/me", ANN, cookie).status == 200  # and it is seen again
        (seen,) = pg_conn.execute("SELECT now() - last_seen_at FROM web_sessions").fetchone()
        assert seen.total_seconds() < 60
        pg_conn.execute("UPDATE web_sessions SET last_seen_at = now() - interval '7 days 1 second'")
        resp = call(web, "GET", "/api/me", ANN, cookie)
        assert resp.status == 401
        assert resp.json()["error"] == "signed_out"
        assert _rows(pg_conn) == []
        cookie = sign_in(web, ANN)
        pg_conn.execute("UPDATE web_sessions SET ends_at = now() - interval '1 second'")
        assert call(web, "GET", "/api/me", ANN, cookie).status == 401
        assert _rows(pg_conn) == []


def test_sign_out_removes_the_session(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with web_on_node(pg_dsn) as (_node, web, _):
        cookie = sign_in(web, ANN)
        resp = call(web, "POST", "/api/session/end", ANN, cookie)
        assert resp.status == 200
        assert "Max-Age=0" in resp.header("Set-Cookie")
        assert _rows(pg_conn) == []
        assert call(web, "GET", "/api/me", ANN, cookie).status == 401
        assert call(web, "GET", "/api/me", ANN, "made-up-value").status == 401


def test_a_person_the_node_stops_approving_is_refused(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn, node_env={"CULTURE_CHAT_REGISTRY_REFRESH": "0.05"}) as (node, web, _):
        _alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        assert call(web, "GET", "/api/rooms", ANN, cookie).status == 200
        set_state(pg_conn, ANN, "removed")
        deadline = time.monotonic() + 10  # the node acts within one refresh of its copy
        status = 200
        # A request in flight at the moment the node closes the person's session is answered
        # 503 (try again) once; the request after it is the node's refusal.
        while status in (200, 503) and time.monotonic() < deadline:
            status = call(web, "GET", "/api/rooms", ANN, cookie).status
        assert status == 403
        assert _rows(pg_conn) == []
