"""The pages' text: every piece of chat text is escaped where it is written into the page.

Unit tests of ``culture_chat.web.html`` (no node): escaping, links made clickable for http and
https only, and nothing else turned into markup.
"""

from __future__ import annotations

from html.parser import HTMLParser

from culture_chat.web import html

SCRIPT = "<script>window.__pwned=1</script>"
HANDLER = '<img src=x onerror="window.__pwned=2">'
JS_LINK = '<a href="javascript:window.__pwned=3">click</a>'
NOREL = 'rel="noopener noreferrer"'


class Tags(HTMLParser):
    """Every start tag with its attributes, and the text, as a browser would parse them."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


def parsed(markup: str) -> Tags:
    tags = Tags()
    tags.feed(markup)
    tags.close()
    return tags


def test_escape_turns_markup_into_text() -> None:
    for payload in (SCRIPT, HANDLER, JS_LINK, "a & b \"q\" 'r'"):
        out = html.esc(payload)
        found = parsed(out)
        assert found.tags == []
        assert "".join(found.text) == payload


def test_message_text_is_text_with_its_markup_escaped() -> None:
    for payload in (SCRIPT, HANDLER, JS_LINK):
        out = html.message_text(payload)
        found = parsed(out)
        assert [t for t, _ in found.tags if t != "a"] == []
        assert "".join(found.text) == payload


def test_an_entity_typed_in_a_message_stays_the_characters_typed() -> None:
    typed = "&lt;script&gt;alert(1)&lt;/script&gt; &#60;b&#62;"
    out = html.message_text(typed)
    assert "&amp;lt;script&amp;gt;" in out
    assert "".join(parsed(out).text) == typed


def test_http_and_https_links_are_clickable_with_noopener() -> None:
    out = html.message_text("see https://example.com/a?b=1&c=2. and http://example.com")
    found = parsed(out)
    links = [attrs for tag, attrs in found.tags if tag == "a"]
    assert [a["href"] for a in links] == ["https://example.com/a?b=1&c=2", "http://example.com"]
    for attrs in links:
        assert attrs["rel"] == "noopener noreferrer"
    assert NOREL in out
    assert "".join(found.text) == "see https://example.com/a?b=1&c=2. and http://example.com"


def test_no_other_scheme_becomes_a_link() -> None:
    for text in (
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:x",
        "file:///etc/hosts",
        "//example.com/x",
        "https:/broken",
        "https://",
    ):
        out = html.message_text(text)
        assert [t for t, _ in parsed(out).tags if t == "a"] == [], text
        assert "".join(parsed(out).text) == text


def test_a_link_that_hides_markup_in_its_address_is_cut_at_the_markup() -> None:
    out = html.message_text('https://example.com/"onmouseover="x" <b>')
    found = parsed(out)
    links = [attrs for tag, attrs in found.tags if tag == "a"]
    assert [a["href"] for a in links] == ["https://example.com/"]
    for _tag, attrs in found.tags:
        assert not any(name.startswith("on") for name in attrs)


def test_lines_are_kept_and_a_long_unbroken_string_is_left_whole() -> None:
    out = html.message_text("one\ntwo")
    assert [t for t, _ in parsed(out).tags] == ["br"]
    long = "A" * 20000
    assert long in html.message_text(long)


def test_a_link_regex_is_linear_on_a_hostile_string() -> None:
    hostile = "https://" + "a." * 8000 + "!" * 8000
    out = html.message_text(hostile)
    assert "".join(parsed(out).text) == hostile
