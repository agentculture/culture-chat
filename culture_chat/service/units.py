"""The systemd user units of a node: one for the server and one for the bridge.

Conventions follow culture's ``docs/durable-mesh.md`` where they apply: one unit per
long-running piece, named by node; ``Restart=on-failure`` with ``RestartSec=5``;
``WantedBy=default.target`` (with ``loginctl enable-linger`` the unit starts at boot); the
dependent unit carries ``After=`` and ``Wants=`` (never ``Requires=``) on the server. The
ExecStart names ``<root>/current/bin/culture-chat``, a path that survives an upgrade because
``current`` is a symlink the upgrade flips.

The bridge unit runs ``bridge run --as <agent>`` (the bridge's own account on this node)
and reads its secret from ``<state>/bridge.env`` (``CULTURE_CHAT_CREDENTIAL=<secret>``,
mode 0600). The file is required: without it systemd does not start the unit, rather
than restarting a bridge that has no secret every five seconds.
"""

from __future__ import annotations

import re
from pathlib import Path

RESTART_SEC = 5
_UNSAFE = re.compile(r"[\s%$\"'\\;]")
_AGENT = re.compile(r"[a-z0-9]{1,32}-[a-z0-9_]+(-[a-z0-9_]+)*", re.ASCII)
_LISTEN = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3}|\[[0-9A-Fa-f:.]+\]):(\d{1,5})", re.ASCII)


class UnitError(ValueError):
    """A value that would be read differently by systemd than it was meant."""


def server_unit_name(node: str) -> str:
    return f"culture-chat-server-{node}.service"


def bridge_unit_name(node: str) -> str:
    return f"culture-chat-bridge-{node}.service"


def _safe(value: Path | str) -> str:
    text = str(value)
    if _UNSAFE.search(text):
        raise UnitError(
            f"a path with a space, quote, backslash, % or $ cannot go in a unit: {text!r}"
        )
    if not text.startswith("/"):
        raise UnitError(f"a unit needs absolute paths, got {text!r}")
    return text


def bridge_agent(node: str, agent: str) -> str:
    """The bridge's account, an agent id of this node; refused if systemd could misread it."""
    if not _AGENT.fullmatch(agent) or not agent.startswith(f"{node}-"):
        raise UnitError(f"the bridge's account must be an agent id of node {node}: {agent!r}")
    return agent


def link_listen(address: str) -> str:
    """``<ip>:<port>`` for the node's ``--listen``; refused if it is not one."""
    found = _LISTEN.fullmatch(address)
    if not found or not 0 < int(found.group(2)) < 65536:
        raise UnitError(f"a link listen address is <ip>:<port>, got {address!r}")
    return address


def render_server(
    node: str, root: Path, state: Path, socket: Path, listen: str | None = None
) -> str:
    binary = _safe(root / "current" / "bin" / "culture-chat")
    links = f" --listen {link_listen(listen)}" if listen else ""
    paths = f"--socket {_safe(socket)} --state-dir {_safe(state)}{links}"
    return f"""\
[Unit]
Description=culture-chat node {node}

[Service]
Type=simple
ExecStart={binary} server run --node {node} {paths}
Restart=on-failure
RestartSec={RESTART_SEC}

[Install]
WantedBy=default.target
"""


def render_bridge(node: str, root: Path, state: Path, socket: Path, agent: str) -> str:
    binary = _safe(root / "current" / "bin" / "culture-chat")
    account = bridge_agent(node, agent)
    server = server_unit_name(node)
    return f"""\
[Unit]
Description=culture-chat run bridge {node}
After={server}
Wants={server}

[Service]
Type=simple
Environment=CULTURE_CHAT_SOCKET={_safe(socket)}
Environment=CULTURE_CHAT_STATE_DIR={_safe(state)}
EnvironmentFile={_safe(state / "bridge.env")}
ExecStart={binary} bridge run --as {account}
Restart=on-failure
RestartSec={RESTART_SEC}

[Install]
WantedBy=default.target
"""
