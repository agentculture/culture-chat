"""The pages in tests: a page asked for as a browser asks, a plain form post, and its markup.

Built on ``tests/web_support.py`` (a real web program before a real node). A page is a GET
with the page's Host and no Origin, as a browser's navigation sends it; a form post carries the
page's Origin, as a browser sends it for a form of the page itself.
"""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urlencode

from tests.web_support import Resp, Web, build, call, exchange, person_headers

HTML_TYPE = "text/html; charset=utf-8"
FORM_TYPE = "application/x-www-form-urlencoded"


def page(web: Web, target: str, email: str, cookie: str | None) -> Resp:
    return call(web, "GET", target, email, cookie, origin=None)


def form(web: Web, target: str, email: str, cookie: str | None, fields: dict, **kw) -> Resp:
    body = urlencode(fields).encode()
    extra = [("Content-Type", FORM_TYPE), ("Content-Length", str(len(body)))]
    headers = person_headers(email, cookie, extra=extra, **kw)
    return exchange(web.socket, build("POST", target, headers, body))


class Markup(HTMLParser):
    """A page as a browser parses it: start tags with attributes, and the text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)

    def all(self, tag: str) -> list[dict[str, str | None]]:
        return [attrs for name, attrs in self.tags if name == tag]

    def joined(self) -> str:
        return "".join(self.text)


def markup(resp: Resp) -> Markup:
    parsed = Markup()
    parsed.feed(resp.body.decode("utf-8"))
    parsed.close()
    return parsed


def forms(parsed: Markup) -> list[dict]:
    """Each form's action with the hidden fields that follow it, in order."""
    found: list[dict] = []
    for tag, attrs in parsed.tags:
        if tag == "form":
            found.append({"action": attrs.get("action"), "fields": {}})
        elif tag == "input" and attrs.get("type") == "hidden" and found:
            found[-1]["fields"][attrs.get("name")] = attrs.get("value")
    return found
