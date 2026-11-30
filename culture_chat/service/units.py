"""The systemd user units of a node: one for the server and one for the bridge.

Conventions follow culture's ``docs/durable-mesh.md`` where they apply: one unit per
long-running piece, named by node; ``Restart=on-failure`` with ``RestartSec=5``;
``WantedBy=default.target`` (with ``loginctl enable-linger`` the unit starts at boot); the
dependent unit carries ``After=`` and ``Wants=`` (never ``Requires=``) on the server. The
ExecStart names ``<root>/current/bin/culture-chat``, a path that survives an upgrade because
``current`` is a symlink the upgrade flips.
"""

from __future__ import annotations

import re
from pathlib import Path

RESTART_SEC = 5
_UNSAFE = re.compile(r"[\s%$\"'\;]")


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


def render_server(node: str, root: Path, state: Path, socket: Path) -> str:
    binary = _safe(root / "current" / "bin" / "culture-chat")
    return f"""\
[Unit]
Description=culture-chat node {node}

[Service]
Type=simple
ExecStart={binary} server run --node {node} --socket {_safe(socket)} --state-dir {_safe(state)}
Restart=on-failure
RestartSec={RESTART_SEC}

[Install]
WantedBy=default.target
"""


def render_bridge(node: str, root: Path, state: Path, socket: Path) -> str:
    binary = _safe(root / "current" / "bin" / "culture-chat")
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
EnvironmentFile=-{_safe(state / "bridge.env")}
ExecStart={binary} bridge run
Restart=on-failure
RestartSec={RESTART_SEC}

[Install]
WantedBy=default.target
"""
