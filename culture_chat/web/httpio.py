"""HTTP/1.1 requests, read defensively from an asyncio stream (standard library only).

One request per connection: the web program answers and closes (``Connection: close``), so no
second request ever shares a connection with the first and a request can never be split or
joined across two. On top of that the parser refuses every shape that lets two readers disagree
on where a request ends (request smuggling), and bounds everything it reads:

- the request line: ``METHOD SP origin-form SP HTTP/1.1`` with CRLF, at most
  :attr:`Limits.line` bytes (414 past it); methods other than GET, HEAD and POST are 405;
  another version is 505; an absolute or authority target is 400;
- header lines: ``name: value`` with CRLF only, a token name with no space before the colon,
  no obs-fold (a line starting with space or tab), no NUL, CR or LF in a value; at most
  :attr:`Limits.header_count` lines and :attr:`Limits.header_bytes` bytes (431 past either);
- ``Host`` exactly once; ``Content-Length`` at most once, digits only, at most
  :attr:`Limits.body` (413 past it); any ``Transfer-Encoding`` is refused (501), and with a
  ``Content-Length`` it is 400; a body shorter than its length is 400;
- the headers the program decides on (Origin, Cookie, the proxy's identity headers) at most
  once each;
- the whole request within ``deadline`` seconds (408), so a slow client cannot hold a
  connection open by trickling bytes.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field

METHODS = ("GET", "HEAD", "POST")
#: Headers that must not repeat: the program decides on each of them.
SINGLE = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "origin",
        "cookie",
        "tailscale-user-login",
        "tailscale-user-name",
        "tailscale-user-profile-pic",
    }
)
REQUEST_DEADLINE = 10.0
#: The most seconds one write (a response, or one event of a stream) may wait for its reader.
WRITE_DEADLINE = 30.0
_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_TARGET = re.compile(r"^/[\x21-\x7e]*$")
_BAD_VALUE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


@dataclass(frozen=True)
class Limits:
    line: int = 8192
    header_count: int = 64
    header_bytes: int = 16384
    body: int = 65536


LIMITS = Limits()


class HttpError(Exception):
    """The request cannot be served: ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


@dataclass
class Request:
    method: str
    target: str
    path: str
    query: str
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def header(self, name: str) -> str | None:
        """A header's value (names are case-insensitive), or ``None``."""
        return self.headers.get(name.lower())


async def _line(reader: asyncio.StreamReader, limit: int, status: int, what: str) -> bytes:
    """One CRLF-terminated line without its CRLF; ``status`` when it is longer than ``limit``."""
    try:
        raw = await reader.readuntil(b"\n")
    except asyncio.LimitOverrunError:
        raise HttpError(status, f"the {what} is too long") from None
    except asyncio.IncompleteReadError as err:
        if not err.partial:
            raise EOFError from None
        raise HttpError(400, f"the {what} ended early") from None
    if len(raw) > limit + 2:
        raise HttpError(status, f"the {what} is too long")
    if not raw.endswith(b"\r\n") or b"\r" in raw[:-2]:
        raise HttpError(400, f"the {what} must end with CRLF")
    return raw[:-2]


def _request_line(raw: bytes) -> tuple[str, str]:
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise HttpError(400, "the request line is not ASCII") from None
    parts = text.split(" ")
    if len(parts) != 3 or not all(parts):
        raise HttpError(400, "the request line is METHOD SP target SP version")
    method, target, version = parts
    if not _TOKEN.match(method):
        raise HttpError(400, "the method is not a token")
    if method not in METHODS:
        raise HttpError(405, f"{method[:16]} is not served")
    if version != "HTTP/1.1":
        raise HttpError(505, "only HTTP/1.1 is served")
    if not _TARGET.match(target) or "#" in target:
        raise HttpError(400, "the target is a path from /")
    return method, target


def _header(raw: bytes) -> tuple[str, str]:
    if raw[:1] in (b" ", b"\t"):
        raise HttpError(400, "a folded header line (obs-fold) is refused")
    name, colon, value = raw.partition(b":")
    try:
        name_text = name.decode("ascii")
    except UnicodeDecodeError:
        raise HttpError(400, "a header name is not ASCII") from None
    if not colon or not _TOKEN.match(name_text):
        raise HttpError(400, "a header line is name: value, the name a token")
    value_text = value.decode("latin-1").strip(" \t")
    if _BAD_VALUE.search(value_text):
        raise HttpError(400, "a header value holds a control character")
    return name_text.lower(), value_text


async def _headers(reader: asyncio.StreamReader, limits: Limits) -> dict[str, str]:
    headers: dict[str, str] = {}
    count = size = 0
    while True:
        raw = await _line(reader, limits.line, 431, "header line")
        if not raw:
            return headers
        count, size = count + 1, size + len(raw) + 2
        if count > limits.header_count or size > limits.header_bytes:
            raise HttpError(431, "the headers are too many or too large")
        name, value = _header(raw)
        if name in headers:
            if name in SINGLE:
                raise HttpError(400, f"{name} may appear once")
            headers[name] = f"{headers[name]}, {value}"
        else:
            headers[name] = value


def _length(headers: dict[str, str], limits: Limits) -> int:
    if "transfer-encoding" in headers:
        if "content-length" in headers:
            raise HttpError(400, "Content-Length and Transfer-Encoding together are refused")
        raise HttpError(501, "Transfer-Encoding is not served; send Content-Length")
    text = headers.get("content-length")
    if text is None:
        return 0
    if not text.isascii() or not text.isdigit() or len(text) > 12:
        raise HttpError(400, "Content-Length is digits only")
    length = int(text)
    if length > limits.body:
        raise HttpError(413, f"the body is larger than {limits.body} bytes")
    return length


async def _read(reader: asyncio.StreamReader, limits: Limits) -> Request | None:
    try:
        first = await _line(reader, limits.line, 414, "request line")
    except EOFError:
        return None
    method, target = _request_line(first)
    try:
        headers = await _headers(reader, limits)
    except EOFError:
        raise HttpError(400, "the request ended inside its headers") from None
    if not headers.get("host"):
        raise HttpError(400, "Host is required")
    length = _length(headers, limits)
    try:
        body = await reader.readexactly(length) if length else b""
    except asyncio.IncompleteReadError:
        raise HttpError(400, "the body is shorter than its Content-Length") from None
    path, _, query = target.partition("?")
    return Request(method, target, path, query, headers, body)


async def read_request(
    reader: asyncio.StreamReader, *, deadline: float = REQUEST_DEADLINE, limits: Limits = LIMITS
) -> Request | None:
    """The next request; ``None`` when the connection closed before its first byte.

    The reader's own limit must be above ``limits.line`` (the server uses ``line + 2``).
    Raises :class:`HttpError` for anything malformed, too large, or slower than ``deadline``.
    """
    try:
        return await asyncio.wait_for(_read(reader, limits), deadline)
    except TimeoutError:
        raise HttpError(408, "the request did not arrive in time") from None
