"""Where a request came from: the page's own name, or a refusal.

The private network proof is ambient: the proxy states the user on every request, whichever
page made the browser send it. So the web program itself refuses what another site could make a
browser send (spec claim c2, design record Decision 3), and does not rely on the cookie's
SameSite for it:

- every request whose method changes anything (every method but GET and HEAD), and every event
  stream, needs ``Origin`` equal to ``https://<public_name>`` and ``Host`` equal to
  ``<public_name>``; a missing Origin is a refusal, and Referer is never read;
- every other personal request needs that Host (a page asked for under another name is how
  DNS rebinding reaches a local service).

The name the browser asked for is ``Host``, unless the operator's configuration says
``forwarded_host``: then it is the proxy's ``X-Forwarded-Host``, and a request without one is
refused. Seen on a real machine (2026-12-03): ``tailscale serve`` with a ``unix:`` target sends
``Host: localhost`` and puts the browser's Host in ``X-Forwarded-Host``, replacing one the
browser sent itself. The switch is the operator's statement that the proxy replaces that
header: a page that reached the proxy under another name can set ``X-Forwarded-Host`` itself,
so behind a proxy that passes a browser's own value on, the switch must stay off.

The checks run before anything else of the request: before the cookie is looked up and before
the node is asked anything, so a refused request reaches neither.
"""

from __future__ import annotations

from culture_chat.web.config import WebConfig
from culture_chat.web.httpio import Request
from culture_chat.web.response import Response, refusal

SAFE_METHODS = ("GET", "HEAD")


def asked_host(request: Request, config: WebConfig) -> str | None:
    """The name the browser asked for: ``Host``, or the proxy's ``X-Forwarded-Host`` when the
    configuration says the proxy replaces it (then ``Host`` is the proxy's own and unread)."""
    return request.header("x-forwarded-host" if config.forwarded_host else "host")


def host_refusal(request: Request, config: WebConfig) -> Response | None:
    """A refusal unless the asked name is the configured public name (exactly, port included)."""
    if config.public_name is None:
        return refusal(403, "sign_in_off", "no public name is configured")
    if asked_host(request, config) != config.public_name:
        return refusal(403, "wrong_host", "this page is served under its configured name only")
    return None


def origin_refusal(request: Request, config: WebConfig) -> Response | None:
    """A refusal unless both the Origin and the Host are the page's own."""
    wrong_host = host_refusal(request, config)
    if wrong_host is not None:
        return wrong_host
    if request.header("origin") != config.origin:
        return refusal(403, "wrong_origin", "a change is accepted from the page itself only")
    return None


def refusal_for(request: Request, config: WebConfig, *, stream: bool = False) -> Response | None:
    """The guard for a personal route: Origin and Host for a change or a stream, else Host."""
    if stream or request.method not in SAFE_METHODS:
        return origin_refusal(request, config)
    return host_refusal(request, config)
