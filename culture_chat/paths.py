"""Where a node keeps its files and how it learns its name (standard library only).

- socket: ``$CULTURE_CHAT_SOCKET``, else ``$XDG_RUNTIME_DIR/culture-chat/node.sock``,
  else ``${XDG_STATE_HOME:-$HOME/.local/state}/culture-chat/node.sock`` (protocol
  "The client protocol"; never a shared directory such as ``/tmp``);
- state (store, node key, accounts): ``$CULTURE_CHAT_STATE_DIR``, else
  ``${XDG_STATE_HOME:-$HOME/.local/state}/culture-chat``;
- node name: ``server.name`` in ``$CULTURE_SERVER_YAML``, else ``~/.culture/server.yaml``,
  the same file and rule the culture-agents core reads (protocol "Identities").
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

_SERVER_BLOCK = re.compile(r"^server:[ \t]*\n((?:[ \t]+.*\n?)+)", re.MULTILINE)
_NAME = re.compile(r"^[ \t]+name:[ \t]*[\"']?([a-z0-9]{1,32})[\"']?[ \t]*$", re.MULTILINE)


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home())


def _state_home(env: Mapping[str, str]) -> Path:
    xdg = env.get("XDG_STATE_HOME", "")
    return Path(xdg) if xdg.startswith("/") else _home(env) / ".local" / "state"


def socket_path(env: Mapping[str, str] | None = None) -> Path:
    e = _env(env)
    if e.get("CULTURE_CHAT_SOCKET"):
        return Path(e["CULTURE_CHAT_SOCKET"])
    runtime = e.get("XDG_RUNTIME_DIR", "")
    if runtime.startswith("/"):
        return Path(runtime) / "culture-chat" / "node.sock"
    return _state_home(e) / "culture-chat" / "node.sock"


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    e = _env(env)
    if e.get("CULTURE_CHAT_STATE_DIR"):
        return Path(e["CULTURE_CHAT_STATE_DIR"])
    return _state_home(e) / "culture-chat"


def server_yaml_path(env: Mapping[str, str] | None = None) -> Path:
    e = _env(env)
    if e.get("CULTURE_SERVER_YAML"):
        return Path(e["CULTURE_SERVER_YAML"])
    return _home(e) / ".culture" / "server.yaml"


def read_node_name(env: Mapping[str, str] | None = None) -> str | None:
    """``server.name`` from the local ``server.yaml``; no YAML dependency, one key."""
    try:
        text = server_yaml_path(env).read_text(encoding="utf-8")
    except OSError:
        return None
    block = _SERVER_BLOCK.search(text)
    found = _NAME.search(block.group(1)) if block else None
    return found.group(1) if found else None
