"""One HTTP/1.1 request over a Unix socket, standard library ``socket`` only.

The culture-agents core serves its control API on a Unix socket (its
``contract/README.md``, "Transport"). This module opens only ``AF_UNIX``
sockets: it cannot reach a network address, and it is not a general HTTP
client. Each request uses its own connection with ``Connection: close``; the
answer is read to the end, capped at :data:`MAX_RESPONSE` bytes.
"""

from __future__ import annotations

import re
import socket
import time

MAX_RESPONSE = 8 * 1024 * 1024
_MAX_HEAD = 64 * 1024


_DIGITS = re.compile(rb"\d{1,15}")
_HEX = re.compile(rb"[0-9A-Fa-f]{1,15}")
_STATUS = re.compile(r"\d{3}", re.ASCII)


class HttpError(OSError):
    """The socket is missing, refused, timed out, or the answer is not well-framed HTTP/1.x."""


class TooLarge(HttpError):
    """The answer is longer than :data:`MAX_RESPONSE`: the core is there, the page is too big."""


def request(
    path: str,
    method: str,
    route: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    """Send one request; return (status, lower-cased headers, body)."""
    if not route.startswith("/") or any(c in route for c in "\r\n "):
        raise ValueError(f"not a request path: {route!r}")
    lines = [f"{method} {route} HTTP/1.1", "Host: localhost", "Connection: close"]
    for name, value in (headers or {}).items():
        lines.append(f"{name}: {value}")
    if body is not None:
        lines.append(f"Content-Length: {len(body)}")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + (body or b"")
    return _parse(_exchange(path, raw, timeout))


def _exchange(path: str, raw: bytes, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(raw)
        chunks, size = [], 0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise HttpError("timed out")
            sock.settimeout(left)
            chunk = sock.recv(65536)
            if not chunk:
                return b"".join(chunks)
            size += len(chunk)
            if size > MAX_RESPONSE + _MAX_HEAD:
                raise TooLarge(f"the answer is longer than {MAX_RESPONSE} bytes")
            chunks.append(chunk)
    except socket.timeout:
        raise HttpError("timed out") from None
    except HttpError:
        raise
    except OSError as err:
        raise HttpError(err.strerror or err.__class__.__name__) from None
    finally:
        sock.close()


def _parse(data: bytes) -> tuple[int, dict[str, str], bytes]:
    head, sep, rest = data.partition(b"\r\n\r\n")
    if not sep or len(head) > _MAX_HEAD:
        raise HttpError("the answer has no complete HTTP head")
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/1.") or not _STATUS.fullmatch(parts[1]):
        raise HttpError(f"not an HTTP/1.x status line: {lines[0][:80]!r}")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if colon:
            headers[name.strip().lower()] = value.strip()
    if headers.get("transfer-encoding", "").lower() == "chunked":
        rest = _dechunk(rest)
    elif "content-length" in headers:
        given = headers["content-length"].encode("latin-1")
        if not _DIGITS.fullmatch(given):
            raise HttpError(f"not a Content-Length: {headers['content-length'][:40]!r}")
        length = int(given)
        if len(rest) < length:
            raise HttpError("the answer ended before its Content-Length")
        rest = rest[:length]
    return int(parts[1]), headers, rest


def _dechunk(data: bytes) -> bytes:
    out, pos = [], 0
    while True:
        end = data.find(b"\r\n", pos)
        if end < 0:
            raise HttpError("a chunked answer ended early")
        given = data[pos:end].split(b";")[0].strip()
        if not _HEX.fullmatch(given):
            raise HttpError(f"not a chunk size: {given[:40]!r}")
        size = int(given, 16)
        if size == 0:
            return b"".join(out)
        start = end + 2
        if start + size + 2 > len(data):
            raise HttpError("a chunked answer ended early")
        if data[start + size : start + size + 2] != b"\r\n":
            raise HttpError("a chunk does not end with CRLF")
        out.append(data[start : start + size])
        pos = start + size + 2
