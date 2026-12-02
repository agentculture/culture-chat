"""The private network proof: the login the proxy states for the request.

The private network's HTTPS proxy on this machine (``tailscale serve``) forwards each request
to the web program's Unix socket and adds ``Tailscale-User-Login`` (with ``Tailscale-User-Name``
and ``Tailscale-User-Profile-Pic``) naming the network user who made it; a device that joined
the network without a user (a tagged device) carries none. The web program accepts the statement
only because the request arrived on its own socket, which only its user can open
(``culture_chat/web/listen.py``), and only when the operator turned the proof on.

The login is lower-cased and must look like an address. Whether it names an approved person is
the node's decision at ``hello.person``; the web program reads no people and no grants.
"""

from __future__ import annotations

import re

from culture_chat.web.httpio import Request

LOGIN_HEADER = "tailscale-user-login"
PROOF = "private_network"
_LOGIN = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
MAX_LOGIN = 254


class NoIdentity(Exception):
    """The request carries no usable statement of the user."""


def stated_login(request: Request) -> str:
    """The lower-cased login the proxy stated; :class:`NoIdentity` when there is none."""
    login = (request.header(LOGIN_HEADER) or "").strip().lower()
    if not login:
        raise NoIdentity("the request carries no statement of the user")
    if len(login) > MAX_LOGIN or not _LOGIN.match(login):
        raise NoIdentity("the stated user is not an address")
    return login
