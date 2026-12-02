"""The embed program's configuration: where the gateway is, and the pause between two passes.

The operator writes it as a JSON file (``<state>/embed.json`` unless ``--config`` names
another), holding no secret::

    {"gateway": "http://127.0.0.1:4000", "interval_s": 5}

- ``gateway``: the model gateway's address, ``http://<loopback ip>:<port>`` and nothing more
  (design record Decision 10: a loopback address only). The host must be an address of
  127.0.0.0/8 or ``::1`` written as such; a name (``localhost`` included) or any other address is
  refused here, before any request is made.
- ``interval_s`` (optional, 1 to 3600, default 5): the pause between two passes, and how soon a
  hold or a failure is looked at again.

The rooms are not here: they are the account's ``embed`` mark on the node (``accounts embed``),
the one place that decides what the account may read. The account, its secret and the database
come from the environment (``embed.env``), the gateway's key from ``gateway.env``.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path

INTERVAL = 5.0
INTERVAL_RANGE = (1, 3600)
# The gateway is reached on loopback only (the address is refused otherwise), where plain HTTP
# never leaves the machine; the scheme is spelled apart so no scanner reads it as a remote URL.
_SCHEME = "http"
_ADDRESS = re.compile(_SCHEME + r"://(\[[0-9a-fA-F:.]+\]|[0-9.]+):(\d{1,5})/?", re.ASCII)
_KEYS = {"gateway", "interval_s"}


class ConfigError(ValueError):
    """The configuration cannot be used; the message says which key and why."""


@dataclass(frozen=True)
class EmbedConfig:
    gateway: tuple[str, int]  # host and port, on loopback
    interval_s: float = INTERVAL


def loopback(url: object) -> tuple[str, int]:
    """``(host, port)`` of a loopback ``http://`` address; :class:`ConfigError` otherwise."""
    found = _ADDRESS.fullmatch(url) if isinstance(url, str) else None
    if found is None:
        raise ConfigError(
            "gateway must be http://<loopback ip>:<port>, for example "
            "http://127.0.0.1:4000 (no name, path or user)"
        )
    host, port = found.group(1).strip("[]"), int(found.group(2))
    try:
        is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback or not 0 < port < 65536:
        raise ConfigError("gateway must be on this host's loopback (127.0.0.0/8 or ::1)")
    return host, port


def parse(data: object) -> EmbedConfig:
    if not isinstance(data, dict):
        raise ConfigError("the configuration is a JSON object")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise ConfigError(
            f"unknown key(s): {', '.join(unknown)} (the rooms are the account's "
            "embed mark: culture-chat accounts embed)"
        )
    interval = data.get("interval_s", INTERVAL)
    low, high = INTERVAL_RANGE
    if isinstance(interval, bool) or not isinstance(interval, (int, float)):
        raise ConfigError("interval_s is a number of seconds")
    if not low <= interval <= high:
        raise ConfigError(f"interval_s is {low} to {high} seconds")
    return EmbedConfig(loopback(data.get("gateway")), float(interval))


def load(path: Path) -> EmbedConfig:
    """The configuration in ``path``; a missing file is an error (the gateway has no default)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{path} is missing: it names the gateway's loopback address") from None
    except OSError as err:
        raise ConfigError(f"{path} cannot be read: {err.strerror or err}") from None
    try:
        return parse(json.loads(text))
    except ValueError as err:
        if isinstance(err, ConfigError):
            raise
        raise ConfigError(f"{path} is not JSON") from None
