"""How the embed program's gateway client fails: never with the key, always within its deadline.

A key that the HTTP library would refuse in a header never reaches it; every failure of the
library is a ``GatewayError`` built from fixed words and an exception's type; a request is cut at
its deadline (a gateway that trickles its answer) and at once when the program stops; an answer
over 1 MiB, or with a number float32 cannot hold, is that message's failure, told apart from a
failure of the gateway as a whole. Every test talks to a stand-in on 127.0.0.1.
"""

from __future__ import annotations

import json
import os
import threading
import time

import pytest

from culture_chat.embed import gateway as gw
from tests.embed_support import stand_in


def _key(tail: str = "") -> str:
    return "k-" + os.urandom(8).hex() + tail


@pytest.mark.parametrize("tail", ["\r", "\n", " x", "\x00", "\x7f", "é"])
def test_a_key_the_header_cannot_hold_is_never_sent_or_quoted(tail: str) -> None:
    key = _key(tail)
    with stand_in() as fake:
        gateway = gw.Gateway(fake.server.server_address[:2], key)
        held = gateway.admission()
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a text")
    assert not held.admit
    assert key not in held.reason
    assert key.strip() not in str(caught.value)
    assert "not usable" in str(caught.value)
    assert fake.counts.status == 0


def test_the_key_rule() -> None:
    assert gw.key_ok(_key())
    assert gw.key_ok("!" * gw.MAX_KEY)
    assert not gw.key_ok("!" * (gw.MAX_KEY + 1))
    assert not gw.key_ok("")
    assert not gw.key_ok(None)


def test_a_failure_of_the_http_library_is_a_gateway_error_named_by_type(monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise ValueError("Invalid header value b'Bearer something'")

    with stand_in() as fake:
        gateway = gw.Gateway(fake.server.server_address[:2], _key())
        monkeypatch.setattr(gateway, "_exchange", broken)
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a text")
    assert str(caught.value) == "the gateway's answer broke off: ValueError"
    assert caught.value.kind == gw.SUSPECT


def test_a_trickled_answer_is_cut_at_the_deadline(monkeypatch) -> None:
    monkeypatch.setattr(gw, "EMBED_SECONDS", 0.5)
    with stand_in() as fake:
        fake.embed_body = json.dumps({"data": [{"embedding": [0.5] * 256}]}).encode()
        fake.trickle_s = 0.05  # about 100 seconds for the whole body
        gateway = gw.Gateway(fake.server.server_address[:2], _key())
        began = time.monotonic()
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a text")
        took = time.monotonic() - began
    assert took < 2.0
    assert "deadline" in str(caught.value)
    assert caught.value.kind == gw.SUSPECT


def test_a_stop_cuts_a_request_in_flight() -> None:
    stop = threading.Event()
    with stand_in() as fake:
        fake.delay = 20.0
        gateway = gw.Gateway(fake.server.server_address[:2], _key(), stop=stop)
        threading.Timer(0.2, stop.set).start()
        began = time.monotonic()
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a text")
        took = time.monotonic() - began
        fake.delay = 0.0
    assert took < 1.5
    assert caught.value.kind == gw.WIDE
    assert "stopping" in str(caught.value)


def test_once_stopped_no_request_is_made() -> None:
    stop = threading.Event()
    stop.set()
    with stand_in() as fake:
        gateway = gw.Gateway(fake.server.server_address[:2], _key(), stop=stop)
        assert not gateway.admission().admit
    assert fake.counts.status == 0


@pytest.mark.parametrize(
    "values",
    [[3.5e38] + [0.0] * 255, [-1e300] + [0.0] * 255, [10**400] + [0.0] * 255],
    ids=["above float32", "far below float32", "an integer beyond float"],
)
def test_a_number_float32_cannot_hold_is_that_messages_failure(values: list) -> None:
    with stand_in() as fake:
        fake.embed_body = ('{"data": [{"embedding": [%s]}]}' % ",".join(map(str, values))).encode()
        gateway = gw.Gateway(fake.server.server_address[:2], _key())
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a text")
    assert caught.value.kind == gw.MESSAGE
    assert "float32" in str(caught.value)


def test_the_largest_float32_is_taken() -> None:
    with stand_in() as fake:
        fake.embed_body = json.dumps({"data": [{"embedding": [3.4e38] * 256}]}).encode()
        vector = gw.Gateway(fake.server.server_address[:2], _key()).embed("a text")
    assert vector[0] == pytest.approx(3.4e38)


def test_an_answer_over_one_mebibyte_is_that_messages_failure() -> None:
    with stand_in() as fake:
        fake.embed_body = b" " * (gw.MAX_BODY + 10)
        gateway = gw.Gateway(fake.server.server_address[:2], _key())
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a text")
    assert caught.value.kind == gw.MESSAGE
    assert not caught.value.permanent


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (429, gw.WIDE),
        (500, gw.SUSPECT),
        (503, gw.SUSPECT),
        (302, gw.WIDE),
        (401, gw.WIDE),  # the key
        (403, gw.WIDE),
        (404, gw.WIDE),  # no route for the model: the machine that serves it is away
        (400, gw.MESSAGE),
        (422, gw.MESSAGE),
    ],
)
def test_each_status_says_what_it_blames(status: int, kind: str) -> None:
    error = gw.status_error(status)
    assert error.kind == kind
    assert error.status == status
    assert error.permanent is (kind == gw.MESSAGE)


UNVERIFIED = b'{"error": {"type": "role_unverified", "code": "role_unverified"}}'


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_refusal_over_the_key_or_the_route_is_not_the_requests(status: int) -> None:
    assert gw.status_error(status).not_request


@pytest.mark.parametrize(
    ("status", "body", "not_request"),
    [
        (503, UNVERIFIED, True),  # the member that serves the model is not verified yet
        (503, b"{}", False),
        (503, b"not json", False),
        (503, b'{"error": "role_unverified"}', False),
        (503, b'{"error": {"code": ["role_unverified"]}}', False),
        (500, UNVERIFIED, False),  # the code is read for a 503 only
        (400, UNVERIFIED, False),
    ],
)
def test_a_503_is_about_the_route_only_when_its_code_says_so(status, body, not_request) -> None:
    error = gw.status_error(status, body)
    assert error.not_request is not_request
    assert error.kind == (gw.WIDE if not_request else gw.status_error(status).kind)
    assert "role_unverified" not in str(error)  # nothing of the body is in the text


@pytest.mark.parametrize("status", [401, 404])
def test_a_refusal_with_a_body_over_one_mebibyte_is_still_read_by_its_status(status: int) -> None:
    with stand_in() as fake:
        fake.embed_status = status
        fake.refusal_body = b" " * (gw.MAX_BODY + 10)
        gateway = gw.Gateway(fake.server.server_address[:2], _key())
        with pytest.raises(gw.GatewayError) as caught:
            gateway.embed("a text")
    assert caught.value.not_request
    assert caught.value.kind == gw.WIDE


def test_a_missing_route_says_so() -> None:
    assert "no route for the model" in str(gw.status_error(404))
    assert "key was not accepted" in str(gw.status_error(401))


def test_an_unreachable_gateway_blames_no_message() -> None:
    with stand_in() as fake:
        address = fake.server.server_address[:2]
    gateway = gw.Gateway(address, _key())
    with pytest.raises(gw.GatewayError) as caught:
        gateway.embed("a text")
    assert caught.value.kind == gw.WIDE
