"""Text into the pages: everything escaped where it is written, links for http and https only.

Every piece of text that comes from a run, an agent or a person goes into a page through
:func:`esc` (an element's text or an attribute's value) or :func:`message_text` (a message's
body). Nothing in chat text is ever markup: no markdown, no entities passed through (an entity a
person typed is shown as the characters typed), no element, no attribute. The one thing made of
it is a link, and only for an ``http`` or ``https`` address with a host; it opens with
``rel="noopener noreferrer"``. Every other scheme (``javascript:``, ``data:``, ...) stays text.

The address pattern is a single character class repeated, so matching is linear in the text's
length whatever the text holds.
"""

from __future__ import annotations

import html as _html
import re

from culture_chat.web.urlcodec import has_host

#: An http or https address: the scheme, ``//`` and what follows up to a space, a quote or ``<``.
_ADDRESS = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
#: Characters that end a sentence more often than an address; left outside the link.
_TRAILING = ".,;:!?)]}*_~"
LINK_REL = "noopener noreferrer"


def esc(value: object) -> str:
    """``value`` as text in an element or a double-quoted attribute."""
    return _html.escape(str(value), quote=True)


def _link(address: str) -> str | None:
    """The link for ``address``, or ``None`` when it is not an http(s) address with a host."""
    scheme = address.partition("://")[0].lower()
    if scheme not in ("http", "https") or not has_host(address):
        return None
    return f'<a href="{esc(address)}" rel="{LINK_REL}" target="_blank">{esc(address)}</a>'


def _line(text: str) -> str:
    out: list[str] = []
    end = 0
    for found in _ADDRESS.finditer(text):
        address = found.group(0).rstrip(_TRAILING)
        link = _link(address)
        if link is None:
            continue
        out.append(esc(text[end : found.start()]))
        out.append(link)
        end = found.start() + len(address)
    out.append(esc(text[end:]))
    return "".join(out)


def message_text(text: str) -> str:
    """A message's body: escaped text, its lines kept, its http(s) addresses made links."""
    lines = text.replace("\r\n", "\n").split("\n")
    return "<br>".join(_line(line) for line in lines)


def plain_text(text: str) -> str:
    """Run output: escaped text with its lines kept and no link at all."""
    lines = text.replace("\r\n", "\n").split("\n")
    return "<br>".join(esc(line) for line in lines)
