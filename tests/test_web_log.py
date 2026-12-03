"""The web program's log says what happened and how long it took, and never who or what.

One line per request, per stream opened and closed and per chat event written to a page; no
line holds a login, a message's text, a query string or a cookie (``culture_chat/web/weblog.py``).
"""

from __future__ import annotations

import re
import time

from culture_chat.web.weblog import tag
from tests.person_support import ANN, add_person, open_person, room_with
from tests.web_support import Stream, call, exchange, sign_in, web_on_node

SECRET_TEXT = "a text no log may hold 7f3k"


def _lines(web, pattern: str, count: int = 1) -> list[str]:
    """The log's lines matching ``pattern`` once ``count`` of them are there (waits 10 s)."""
    deadline = time.monotonic() + 10
    while True:
        found = [x for x in web.stderr_text().splitlines() if re.search(pattern, x)]
        if len(found) >= count or time.monotonic() > deadline:
            return found
        time.sleep(0.05)


def test_requests_streams_and_events_are_logged_without_login_or_text(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        with open_person(node, ANN) as ann:
            ann.join(room)
        cookie = sign_in(web, ANN)
        who = tag(ANN)
        stream = Stream(web, ANN, cookie)
        try:
            assert stream.head() == 200
            assert stream.next()[0] == "ready"
            assert _lines(web, f"stream opened person={who}$") != []
            body = {"room": room, "text": SECRET_TEXT}
            assert call(web, "POST", "/api/messages", ANN, cookie, body).status == 200
            assert stream.next()[0] == "chat"
            sent = _lines(web, rf"event position=\d+ type=message\.post lag_ms=\d+ person={who}$")
            assert len(sent) == 1
            lag = int(re.search(r"lag_ms=(\d+)", sent[0]).group(1))
            assert lag < 5000
            # a second page's stream, ended by its own sign-out, is logged with the reason
            other = sign_in(web, ANN)
            second = Stream(web, ANN, other)
            try:
                assert second.head() == 200
                assert _lines(web, "stream opened", 2) != []
                assert call(web, "POST", "/api/session/end", ANN, other).status == 200
                closed = _lines(
                    web, rf"stream closed why=signed_out seconds=\d+ events=0 person={who}$"
                )
                assert len(closed) == 1
            finally:
                second.close()
        finally:
            stream.close()
        posted = _lines(
            web, rf"request method=POST path=/api/messages status=200 ms=\d+ person={who}$"
        )
        assert len(posted) == 1
        assert call(web, "GET", "/api/me", None, None, origin=None).status == 401
        assert _lines(web, r"request method=GET path=/api/me status=401 ms=\d+ person=-$") != []
        text = web.stderr_text()
        assert ANN not in text
        assert SECRET_TEXT not in text
        assert cookie not in text


def test_a_query_string_and_the_health_route_stay_out_of_the_log(pg_dsn) -> None:
    with web_on_node(pg_dsn) as (_node, web, _):
        raw = b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n"
        assert exchange(web.socket, raw).status == 200
        raw = b"GET /nowhere?secret=in-the-query HTTP/1.1\r\nHost: x\r\n\r\n"
        assert exchange(web.socket, raw).status == 404
        assert _lines(web, r"request method=GET path=/nowhere status=404") != []
        text = web.stderr_text()
        assert "in-the-query" not in text
        assert "/health" not in text


def test_a_request_the_program_cannot_read_is_logged_as_refused(pg_dsn) -> None:
    with web_on_node(pg_dsn) as (_node, web, _):
        assert exchange(web.socket, b"BREW /x HTTP/1.1\r\nHost: x\r\n\r\n").status in (405, 501)
        assert exchange(web.socket, b"GET /x HTTP/9.9\r\nHost: x\r\n\r\n").status == 505
        assert _lines(web, r"request refused status=505$") != []
