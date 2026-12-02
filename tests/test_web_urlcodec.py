"""The pages' query strings and form bodies, encoded and read without ``urllib``.

``tests/test_web_boundaries.py`` keeps every HTTP library out of the web package, ``urllib``
included, so ``culture_chat.web.urlcodec`` does the little the pages need.
"""

from __future__ import annotations

import pytest

from culture_chat.web import urlcodec


def test_a_query_is_encoded_with_only_unreserved_characters_left_as_they_are() -> None:
    encoded = urlcodec.encode({"room": "thor.01ABC.2", "q": "a b&c=d/é"})
    assert encoded == "room=thor.01ABC.2&q=a%20b%26c%3Dd%2F%C3%A9"


def test_a_query_reads_back_what_was_encoded() -> None:
    fields = {"room": "thor.01ABC.2", "text": "line one\nline two & <b> = é +"}
    assert urlcodec.parse(urlcodec.encode(fields)) == {k: [v] for k, v in fields.items()}


def test_a_form_body_turns_plus_into_a_space_and_keeps_repeats() -> None:
    assert urlcodec.parse("text=a+b%2Bc&room=r&room=s") == {"text": ["a b+c"], "room": ["r", "s"]}
    assert urlcodec.parse("") == {}
    assert urlcodec.parse("flag&x=") == {"flag": [""], "x": [""]}


def test_a_broken_escape_or_too_many_fields_is_refused() -> None:
    for bad in ("a=%zz", "a=%4", "a=%ff%fe"):
        with pytest.raises(ValueError):
            urlcodec.parse(bad)
    many = "&".join(f"f{i}=1" for i in range(10))
    with pytest.raises(ValueError):
        urlcodec.parse(many, max_fields=8)


@pytest.mark.parametrize(
    ("address", "host"),
    [
        ("https://example.com/a", True),
        ("http://example.com", True),
        ("https://user@example.com:8080/x?y#z", True),
        ("https://", False),
        ("https:///path", False),
        ("https://@/x", False),
        ("https://:80/", False),
    ],
)
def test_an_address_has_a_host_or_not(address: str, host: bool) -> None:
    assert urlcodec.has_host(address) is host
