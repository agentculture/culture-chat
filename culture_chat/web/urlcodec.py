"""Query strings and form bodies for the pages, without ``urllib``.

The web package imports no HTTP library (``tests/test_web_boundaries.py``), ``urllib`` included,
so the little the pages need is here: percent-encoding a query, reading a query or an
``application/x-www-form-urlencoded`` body, and telling whether an http(s) address names a host.
Every function is a single pass over its input.
"""

from __future__ import annotations

#: Characters left as they are in a query (RFC 3986 unreserved).
_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_HEX = "0123456789abcdefABCDEF"
MAX_FIELDS = 16


def quote(text: str) -> str:
    return "".join(chr(b) if b in _UNRESERVED else f"%{b:02X}" for b in text.encode("utf-8"))


def encode(fields: dict[str, str]) -> str:
    """``name=value&...`` with every name and value percent-encoded."""
    return "&".join(f"{quote(k)}={quote(v)}" for k, v in fields.items())


def unquote(text: str) -> str:
    """A form value: ``+`` is a space, ``%XX`` a byte; the bytes must be UTF-8."""
    out = bytearray()
    index, size = 0, len(text)
    while index < size:
        char = text[index]
        if char == "%":
            pair = text[index + 1 : index + 3]
            if len(pair) != 2 or pair[0] not in _HEX or pair[1] not in _HEX:
                raise ValueError("a broken percent escape")
            out.append(int(pair, 16))
            index += 3
            continue
        out += b" " if char == "+" else char.encode("utf-8")
        index += 1
    return out.decode("utf-8")  # a UnicodeDecodeError is a ValueError


def parse(text: str, max_fields: int = MAX_FIELDS) -> dict[str, list[str]]:
    """Each name with its values, in order; a ``ValueError`` past ``max_fields`` fields."""
    found: dict[str, list[str]] = {}
    if not text:
        return found
    pairs = text.split("&")
    if len(pairs) > max_fields:
        raise ValueError("too many fields")
    for pair in pairs:
        name, _, value = pair.partition("=")
        found.setdefault(unquote(name), []).append(unquote(value))
    return found


def has_host(address: str) -> bool:
    """Whether an ``http://`` or ``https://`` address names a host after its ``//``."""
    _, sep, rest = address.partition("://")
    if not sep:
        return False
    end = len(rest)
    for mark in "/?#":
        at = rest.find(mark)
        if at != -1:
            end = min(end, at)
    host = rest[:end].rpartition("@")[2]
    if host.startswith("["):
        return len(host) > 2 and "]" in host
    return bool(host.partition(":")[0])
