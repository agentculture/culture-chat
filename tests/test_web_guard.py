"""Acceptance: a changing request or an event stream whose Origin or Host is not the page's own
name is refused, and nothing of it reaches the node; and every response carries the headers.

The private network proof is ambient (the proxy states the user on every request, whatever page
sent it), so the web program refuses such requests itself and does not rely on SameSite. The web
program reaches the real node through a tap that keeps every frame it sends.
"""

from __future__ import annotations

from tests.person_support import ANN, BEN, add_person, open_person, room_with
from tests.web_support import (
    ORIGIN,
    PAGE,
    Stream,
    build,
    call,
    exchange,
    on,
    person_headers,
    sign_in,
    sign_in_forwarded,
    web_on_node,
)

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)


def _ann_in_general(pg_conn, node) -> tuple:
    alice, room = room_with(node)
    add_person(pg_conn, ANN, rooms=(room,))
    add_person(pg_conn, BEN, rooms=(room,))
    with open_person(node, ANN) as ann:
        ann.join(room)
    alice.subscribe(rooms=[room])
    return alice, room


def test_a_post_with_another_sites_origin_or_a_wrong_host_is_refused_and_reaches_nothing(
    pg_conn, pg_dsn
) -> None:
    with web_on_node(pg_dsn, tap=True) as (node, web, tap):
        alice, room = _ann_in_general(pg_conn, node)
        cookie = sign_in(web, ANN)
        before = len(tap.frames())
        wrong = [
            {"origin": "https://evil.example"},
            {"origin": ORIGIN, "host": "evil.example"},
            {"origin": None},
            {"origin": "null"},
            {"origin": f"http://{PAGE}"},
            {"origin": f"{ORIGIN}/"},
            {"origin": f"{ORIGIN}:443"},
            {"origin": ORIGIN, "host": f"{PAGE}:8443"},
        ]
        for i, shape in enumerate(wrong):
            body = {"room": room, "text": f"refused {i}"}
            resp = call(web, "POST", "/api/messages", ANN, cookie, body, **shape)
            assert resp.status == 403, (shape, resp.status, resp.body)
        # a sign-in from another site opens no node session for the person it names
        resp = call(web, "POST", "/api/session", BEN, origin="https://evil.example")
        assert resp.status == 403
        assert resp.header("Set-Cookie") is None
        assert tap.frames()[before:] == []
        # the same request from the page itself is accepted: the proof would accept the person
        resp = call(web, "POST", "/api/messages", ANN, cookie, {"room": room, "text": "accepted"})
        assert resp.status == 200, resp.body
        sent = [f for f in tap.frames()[before:] if f.get("frame") == "send"]
        assert [f["data"]["text"] for f in sent] == ["accepted"]
        found = alice.wait_for(lambda f: f["event"]["data"].get("text") == "accepted")
        assert found["event"]["sender"] == {"kind": "person", "email": ANN}
        texts = [f["event"]["data"].get("text") for f in alice.drain()]
        assert not any(t and t.startswith("refused") for t in texts)


def test_an_event_stream_needs_the_pages_origin_and_host(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn, tap=True) as (node, web, tap):
        _ann_in_general(pg_conn, node)
        cookie = sign_in(web, ANN)
        before = len(tap.frames())
        for shape in ({"origin": None}, {"origin": "https://evil.example"}, {"host": "evil"}):
            raw = build("POST", "/api/events", person_headers(ANN, cookie, **shape))
            assert exchange(web.socket, raw).status == 403, shape
        assert tap.frames()[before:] == []
        stream = Stream(web, ANN, cookie)
        try:
            assert stream.head() == 200
            assert stream.next()[0] == "ready"
        finally:
            stream.close()


def test_a_page_asked_for_under_another_host_is_refused(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        _ann_in_general(pg_conn, node)
        cookie = sign_in(web, ANN)
        assert call(web, "GET", "/api/me", ANN, cookie, origin=None).status == 200
        for host in ("evil.example", "127.0.0.1", "localhost", f"{PAGE}.evil.example"):
            resp = call(web, "GET", "/api/me", ANN, cookie, origin=None, host=host)
            assert resp.status == 403, host
            assert ANN not in resp.body.decode()


def test_the_proxys_forwarded_host_is_the_asked_name_only_when_configured(pg_conn, pg_dsn) -> None:
    """The real proxy sends ``Host: localhost`` and the browser's Host in ``X-Forwarded-Host``."""
    ours, theirs = [("X-Forwarded-Host", PAGE)], [("X-Forwarded-Host", "evil.example")]
    with web_on_node(pg_dsn, on(forwarded_host=True)) as (node, web, _):
        _ann_in_general(pg_conn, node)
        cookie = sign_in_forwarded(web, ANN)

        def me(host: str, extra: list | None) -> int:
            return call(web, "GET", "/api/me", ANN, cookie, origin=None, host=host, extra=extra)

        assert me("localhost", ours).status == 200
        # a page asked for under another name is refused whatever Host the proxy then sends
        assert me("localhost", theirs).status == 403
        assert me(PAGE, theirs).status == 403
        # Host itself is the proxy's own and proves nothing: without the header, a refusal
        assert me(PAGE, None).status == 403
        other = "https://x.example"
        resp = call(web, "POST", "/api/session", BEN, host="localhost", extra=ours, origin=other)
        assert resp.status == 403


def test_a_forwarded_host_is_not_believed_unless_configured(pg_conn, pg_dsn) -> None:
    """A page that reached a pass-through proxy under another name can set the header itself."""
    with web_on_node(pg_dsn) as (node, web, _):
        _ann_in_general(pg_conn, node)
        cookie = sign_in(web, ANN)
        forged = [("X-Forwarded-Host", PAGE)]
        resp = call(
            web, "GET", "/api/me", ANN, cookie, origin=None, host="evil.example", extra=forged
        )
        assert resp.status == 403
        resp = call(web, "GET", "/api/me", ANN, cookie, origin=None, host="localhost", extra=forged)
        assert resp.status == 403
        resp = call(web, "GET", "/api/me", ANN, cookie, origin=None)
        assert resp.status == 200


def test_every_response_carries_the_security_headers(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        _ann_in_general(pg_conn, node)
        cookie = sign_in(web, ANN)
        answers = [
            call(web, "GET", "/api/me", ANN, cookie),
            call(web, "GET", "/api/rooms", ANN, cookie),
            call(web, "GET", "/api/me", None, cookie),
            call(web, "GET", "/api/me", ANN, cookie, host="evil"),
            call(web, "GET", "/nowhere", ANN, cookie),
            exchange(web.socket, b"PUT /api/me HTTP/1.1\r\nHost: x\r\n\r\n"),
            exchange(web.socket, b"GET / HTTP/1.1\r\nHost: x\r\nX : y\r\n\r\n"),
            exchange(web.socket, b"GET /health HTTP/1.1\r\nHost: anything\r\n\r\n"),
        ]
        for resp in answers:
            assert resp.header("Content-Security-Policy") == CSP, resp.status
            assert resp.header("X-Content-Type-Options") == "nosniff"
            assert resp.header("Referrer-Policy") == "no-referrer"
            assert resp.header("Cache-Control") == "no-store"
            assert resp.header("Connection") == "close"
        stream = Stream(web, ANN, cookie)
        try:
            assert stream.head() == 200
        finally:
            stream.close()
        head = stream.response
        assert head.header("Content-Type") == "text/event-stream; charset=utf-8"
        assert head.header("Content-Security-Policy") == CSP
        assert head.header("X-Content-Type-Options") == "nosniff"
        assert head.header("Referrer-Policy") == "no-referrer"
        assert head.header("Cache-Control") == "no-store"


def test_the_health_route_says_nothing_personal(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        _ann_in_general(pg_conn, node)
        sign_in(web, ANN)
        resp = exchange(web.socket, b"GET /health HTTP/1.1\r\nHost: anything\r\n\r\n")
        assert resp.status == 200
        assert resp.json() == {"ok": True}
        assert ANN.encode() not in resp.body
        assert b"thor" not in resp.body
