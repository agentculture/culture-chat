"""Responses: the headers every response carries, JSON bodies, and the cookie's text.

Every response, refusals and the event stream included, carries :data:`SECURITY_HEADERS`:
a content security policy that allows nothing but the page's own scripts, styles, images, fonts
and connections (no inline script, no framing, no ``<base>``, forms only to the page itself),
``nosniff``, no referrer, and ``Cache-Control: no-store`` (everything here may be personal).
Each connection carries one request, so every response says ``Connection: close``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

CSP = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    )
)
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cache-Control", "no-store"),
)
JSON_TYPE = "application/json; charset=utf-8"


@dataclass
class Response:
    status: int
    body: bytes = b""
    content_type: str = JSON_TYPE
    headers: list[tuple[str, str]] = field(default_factory=list)

    def head(self, *, length: int | None = None) -> bytes:
        """The status line and headers, ending with the blank line."""
        reason = HTTPStatus(self.status).phrase
        lines = [f"HTTP/1.1 {self.status} {reason}"]
        lines += [f"{k}: {v}" for k, v in SECURITY_HEADERS]
        lines.append(f"Content-Type: {self.content_type}")
        if length is not None:
            lines.append(f"Content-Length: {length}")
        lines += [f"{k}: {v}" for k, v in self.headers]
        lines.append("Connection: close")
        return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")

    def encode(self, *, head_only: bool = False) -> bytes:
        head = self.head(length=len(self.body))
        return head if head_only else head + self.body


def json_response(status: int, data: Any, headers: list[tuple[str, str]] | None = None) -> Response:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(status, body, JSON_TYPE, list(headers or []))


def refusal(status: int, error: str, detail: str = "", **extra: Any) -> Response:
    """A refusal: ``{"error": <code>, "detail": <text>}``; never names the person."""
    data: dict[str, Any] = {"error": error}
    if detail:
        data["detail"] = detail
    data.update(extra)
    return json_response(status, data)


# -- the session cookie ---------------------------------------------------------------

#: ``__Host-``: the browser keeps it only when it is Secure, has Path=/ and no Domain.
COOKIE = "__Host-culture-chat-session"


def set_cookie(value: str, max_age: int) -> tuple[str, str]:
    return (
        "Set-Cookie",
        f"{COOKIE}={value}; Max-Age={max_age}; Path=/; HttpOnly; Secure; SameSite=Lax",
    )


def clear_cookie() -> tuple[str, str]:
    return ("Set-Cookie", f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Lax")


def cookie_value(header: str | None) -> str | None:
    """The session cookie's value from a ``Cookie`` header, if it is there exactly once."""
    if not header:
        return None
    found = []
    for part in header.split(";"):
        name, eq, value = part.strip().partition("=")
        if eq and name == COOKIE:
            found.append(value)
    return found[0] if len(found) == 1 and found[0] else None
