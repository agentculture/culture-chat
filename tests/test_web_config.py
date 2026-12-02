"""The web program's configuration: ``public_name`` is matched whole, and ``:443`` is refused.

A browser drops the default port from ``Origin`` and ``Host``, so a public name written with
``:443`` would make every changing request fail the guard with no clear error; the
configuration refuses it and says why. A trailing newline is not a name.
"""

from __future__ import annotations

import asyncio

import pytest

from culture_chat.web.app import App
from culture_chat.web.config import ConfigError, WebConfig, parse
from culture_chat.web.httpio import Request


@pytest.mark.parametrize(
    "name", ["chat.example.com\n", "chat.example.com\r\n", "chat.example.com:8443\n", " chat"]
)
def test_a_name_with_a_trailing_newline_or_space_is_refused(name: str) -> None:
    with pytest.raises(ConfigError):
        parse({"public_name": name, "proof": "private_network"})


def test_an_explicit_443_is_refused_with_the_reason() -> None:
    with pytest.raises(ConfigError) as err:
        parse({"public_name": "chat.example.com:443", "proof": "private_network"})
    assert "443" in str(err.value)
    assert "drop" in str(err.value)


@pytest.mark.parametrize("name", ["chat.example.com", "chat.example.com:8443", "thor"])
def test_a_plain_name_or_another_port_is_taken(name: str) -> None:
    assert parse({"public_name": name}).public_name == name


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_the_event_stream_answers_get_and_head_with_405(method: str) -> None:
    app = App(WebConfig(), None, None)
    request = Request(method, "/api/events", "/api/events", "")
    response = asyncio.run(app.dispatch(request))
    assert response.status == 405
    assert ("Allow", "POST") in response.headers


def test_the_operators_are_lowercase_emails_and_nobody_by_default() -> None:
    assert parse({}).operators == frozenset()
    named = parse({"operators": ["ann@example.com"]})
    assert named.operators == {"ann@example.com"}
    for wrong in (["Ann@Example.com"], ["ann"], "ann@example.com", [7], ["a@example.com"] * 33):
        with pytest.raises(ConfigError, match="operators"):
            parse({"operators": wrong})
