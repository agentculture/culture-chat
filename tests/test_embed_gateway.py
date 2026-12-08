"""The embed program's reading of the gateway: its admission signal, its address and its answers.

Anything but a fresh, well-formed ``admit: true`` is "do not send": a hold, a missing field, a
non-boolean, a stale or future-stamped sample, a body that is not JSON, an error status, a
redirect. The gateway's address must be loopback; another host is refused before any request.
Every test talks to a stand-in on 127.0.0.1 (``tests/embed_support.py``), never a real gateway.
"""

from __future__ import annotations

import json
import os

import pytest

from culture_chat.embed import gateway as gw
from culture_chat.embed.admission import read_admission
from culture_chat.embed.config import ConfigError, parse
from tests.embed_support import now_rfc3339, stand_in


def _body(**fields) -> bytes:
    base = {"admit": True, "at": now_rfc3339(), "stale_after_s": 10}
    base.update(fields)
    return json.dumps({k: v for k, v in base.items() if v is not ...}).encode()


def _key() -> str:
    return "k-" + os.urandom(8).hex()


def test_a_fresh_admit_is_the_only_go() -> None:
    assert read_admission(_body()).admit


STALE, FUTURE = object(), object()  # an ``at`` 60 s old, 60 s ahead, made when the test runs
UNREADABLE = {
    "hold": {"admit": False, "reason": "pressure"},
    "no admit": {"admit": ...},
    "admit a string": {"admit": "true"},
    "admit a number": {"admit": 1},
    "no at": {"at": ...},
    "at a number": {"at": 1733100000},
    "at not a time": {"at": "yesterday"},
    "stale": {"at": STALE},
    "from the future": {"at": FUTURE},
    "no window": {"stale_after_s": ...},
    "window zero": {"stale_after_s": 0},
    "window a string": {"stale_after_s": "10"},
    "window a boolean": {"stale_after_s": True},
    "window NaN, an old at": {"stale_after_s": float("nan"), "at": STALE},
    "window Infinity, an old at": {"stale_after_s": float("inf"), "at": STALE},
    "window -Infinity": {"stale_after_s": float("-inf")},
    "window of a day": {"stale_after_s": 86400},
    "window huge": {"stale_after_s": 1e308},
    "NaN elsewhere in a fresh admit": {"load": float("nan")},
    "Infinity elsewhere in a fresh admit": {"load": [float("inf")]},
    "not json": b"not json",
    "not an object": b"[true]",
    "empty": b"",
}


@pytest.mark.parametrize("case", sorted(UNREADABLE))
def test_anything_else_says_do_not_send(case: str) -> None:
    given = UNREADABLE[case]
    if isinstance(given, bytes):
        body = given
    else:
        times = {STALE: now_rfc3339(-60), FUTURE: now_rfc3339(60)}
        body = _body(**{k: times.get(v, v) if k == "at" else v for k, v in given.items()})
    found = read_admission(body)
    assert not found.admit
    assert found.reason


def test_the_longest_window_is_still_taken() -> None:
    assert read_admission(_body(stale_after_s=600)).admit


def test_a_window_above_the_bound_says_why() -> None:
    assert "at most 600" in read_admission(_body(stale_after_s=601)).reason


def test_a_hold_names_the_gateways_reason() -> None:
    assert "pressure" in read_admission(_body(admit=False, reason="pressure")).reason


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.5:4000",
        "http://localhost:4000",
        "http://example.com",
        "https://127.0.0.1:4000",
        "http://127.0.0.1:4000/v1",
        "http://user@127.0.0.1:4000",
        "ftp://127.0.0.1:21",
        "http://127.0.0.1",
    ],
)
def test_the_gateway_must_be_a_loopback_http_address(url: str) -> None:
    with pytest.raises(ConfigError):
        parse({"gateway": url})


def test_a_loopback_address_is_taken() -> None:
    assert parse({"gateway": "http://127.0.0.1:4000"}).gateway == ("127.0.0.1", 4000)
    assert parse({"gateway": "http://[::1]:4000"}).gateway == ("::1", 4000)
    with pytest.raises(ConfigError):
        parse({"gateway": "http://127.0.0.1:4000", "rooms": ["x"]})  # rooms are the mark's


def test_another_host_is_refused_before_any_connection(monkeypatch) -> None:
    opened = []
    monkeypatch.setattr(gw.http.client, "HTTPConnection", lambda *a, **k: opened.append(a))
    key = _key()
    with pytest.raises(ValueError):
        gw.Gateway(("10.0.0.5", 4000), key)
    assert opened == []


def test_the_status_and_the_embedding_go_to_the_stand_in() -> None:
    key = _key()
    with stand_in() as fake:
        host, port = fake.server.server_address[:2]
        gateway = gw.Gateway((host, port), key)
        assert gateway.admission().admit
        vector = gateway.embed("hello there")
        fake.admit = False
        held = gateway.admission()
    assert len(vector) == 256
    assert not held.admit
    assert fake.counts.embeddings == 1
    assert fake.counts.bodies == [
        {
            "model": "gemma2-embed",
            "input": "hello there",
            "dimensions": 256,
            "prompt_name": "document",
        }
    ]
    assert fake.counts.auth == [f"Bearer {key}"]


@pytest.mark.parametrize("status", [400, 413, 422])
def test_a_refused_message_is_permanent_and_the_error_holds_no_text(status: int) -> None:
    with stand_in() as fake:
        fake.embed_status = status
        gateway = gw.Gateway(fake.server.server_address[:2], _key())
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a secret plan")
    assert caught.value.permanent
    assert "secret plan" not in str(caught.value)


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
def test_a_busy_or_broken_gateway_is_tried_again(status: int) -> None:
    with stand_in() as fake:
        fake.embed_status = status
        gateway = gw.Gateway(fake.server.server_address[:2], _key())
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("anything")
    assert not caught.value.permanent


def test_an_unreachable_gateway_reads_do_not_send() -> None:
    with stand_in() as fake:
        address = fake.server.server_address[:2]
    found = gw.Gateway(address, _key()).admission()  # the stand-in is gone
    assert not found.admit
    assert "could not be read" in found.reason
