"""The web program's HTTP/1.1 parser: bounded, strict, and closed to request smuggling shapes.

The parser reads from an asyncio stream fed by the test, so each malformed shape is checked
on its own; ``tests/test_web_guard.py`` sends some of them over the real socket.
"""

from __future__ import annotations

import asyncio

import pytest

from culture_chat.web.httpio import LIMITS, HttpError, read_request


def _parse(raw: bytes, *, eof: bool = True):
    async def run():
        reader = asyncio.StreamReader(limit=LIMITS.line + 2)
        reader.feed_data(raw)
        if eof:
            reader.feed_eof()
        return await read_request(reader)

    return asyncio.run(run())


def _status(raw: bytes) -> int:
    with pytest.raises(HttpError) as caught:
        _parse(raw)
    return caught.value.status


def _req(*lines: str, body: bytes = b"") -> bytes:
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def test_a_plain_get_and_a_post_with_a_body_are_read() -> None:
    req = _parse(_req("GET /api/me?x=1 HTTP/1.1", "Host: chat.example.com", "Accept: */*"))
    assert (req.method, req.path, req.query) == ("GET", "/api/me", "x=1")
    assert req.header("host") == "chat.example.com"
    assert req.body == b""
    req = _parse(_req("POST /api/messages HTTP/1.1", "Host: h", "Content-Length: 4", body=b"abcd"))
    assert req.body == b"abcd"


def test_both_content_length_and_transfer_encoding_are_refused() -> None:
    raw = _req(
        "POST / HTTP/1.1", "Host: h", "Content-Length: 4", "Transfer-Encoding: chunked", body=b"0"
    )
    assert _status(raw) == 400


def test_transfer_encoding_alone_is_refused() -> None:
    assert _status(_req("POST / HTTP/1.1", "Host: h", "Transfer-Encoding: chunked")) == 501


def test_a_duplicate_content_length_is_refused_even_when_equal() -> None:
    raw = _req("POST / HTTP/1.1", "Host: h", "Content-Length: 1", "Content-Length: 1", body=b"a")
    assert _status(raw) == 400
    assert _status(_req("POST / HTTP/1.1", "Host: h", "Content-Length: 1, 1", body=b"a")) == 400
    assert _status(_req("POST / HTTP/1.1", "Host: h", "Content-Length: +1", body=b"a")) == 400


def test_an_obs_fold_continuation_line_is_refused() -> None:
    assert _status(_req("GET / HTTP/1.1", "Host: h", "X-A: one", " two")) == 400
    assert _status(_req("GET / HTTP/1.1", "Host: h", "X-A: one", "\ttwo")) == 400


def test_whitespace_before_the_colon_and_bad_names_are_refused() -> None:
    assert _status(_req("GET / HTTP/1.1", "Host: h", "Content-Length : 0")) == 400
    assert _status(_req("GET / HTTP/1.1", "Host: h", "X(A): 1")) == 400
    assert _status(_req("GET / HTTP/1.1", "Host: h", "no colon here")) == 400


def test_a_bare_lf_or_cr_and_a_nul_are_refused() -> None:
    assert _status(b"GET / HTTP/1.1\nHost: h\n\n") == 400
    assert _status(b"GET / HTTP/1.1\r\nHost: h\rX: y\r\n\r\n") == 400
    assert _status(b"GET / HTTP/1.1\r\nHost: h\r\nX: a\x00b\r\n\r\n") == 400


def test_host_is_required_once() -> None:
    assert _status(_req("GET / HTTP/1.1", "Accept: */*")) == 400
    assert _status(_req("GET / HTTP/1.1", "Host: a", "Host: b")) == 400


def test_identity_and_origin_headers_may_not_repeat() -> None:
    assert _status(_req("GET / HTTP/1.1", "Host: h", "Origin: a", "Origin: b")) == 400
    raw = _req("GET / HTTP/1.1", "Host: h", "Tailscale-User-Login: a", "Tailscale-User-Login: b")
    assert _status(raw) == 400


def test_unknown_methods_and_other_versions_are_refused() -> None:
    assert _status(_req("PUT / HTTP/1.1", "Host: h")) == 405
    assert _status(_req("BREW / HTTP/1.1", "Host: h")) == 405
    assert _status(_req("CONNECT h:443 HTTP/1.1", "Host: h")) == 405
    assert _status(_req("GET / HTTP/1.0", "Host: h")) == 505
    assert _status(_req("GET / HTTP/2.0", "Host: h")) == 505
    assert _status(_req("GET http://evil.example/ HTTP/1.1", "Host: h")) == 400
    assert _status(_req("GET  / HTTP/1.1", "Host: h")) == 400


def test_the_request_line_header_count_header_size_and_body_are_bounded() -> None:
    assert _status(_req("GET /" + "a" * LIMITS.line + " HTTP/1.1", "Host: h")) == 414
    many = [f"X-{i}: v" for i in range(LIMITS.header_count + 1)]
    assert _status(_req("GET / HTTP/1.1", "Host: h", *many)) == 431
    assert _status(_req("GET / HTTP/1.1", "Host: h", "X: " + "v" * LIMITS.line)) == 431
    big = [f"X-{i}: " + "v" * 1000 for i in range(LIMITS.header_bytes // 1000 + 1)]
    assert _status(_req("GET / HTTP/1.1", "Host: h", *big)) == 431
    raw = _req("POST / HTTP/1.1", "Host: h", f"Content-Length: {LIMITS.body + 1}")
    assert _status(raw) == 413


def test_a_body_shorter_than_its_length_is_refused() -> None:
    assert _status(_req("POST / HTTP/1.1", "Host: h", "Content-Length: 10", body=b"abc")) == 400


def test_an_empty_connection_is_no_request() -> None:
    assert _parse(b"") is None


def test_a_slow_client_is_cut_off_by_the_deadline() -> None:
    async def run():
        reader = asyncio.StreamReader(limit=LIMITS.line + 2)
        reader.feed_data(b"GET / HTTP/1.1\r\nHo")  # and then nothing more
        with pytest.raises(HttpError) as caught:
            await read_request(reader, deadline=0.2)
        return caught.value.status

    assert asyncio.run(run()) == 408
