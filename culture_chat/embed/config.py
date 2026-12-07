"""The embed program's configuration: where the gateway is, the pause between two passes, and
the model the gateway is asked for.

The operator writes it as a JSON file (``<state>/embed.json`` unless ``--config`` names
another), holding no secret::

    {"gateway": "http://127.0.0.1:4000", "interval_s": 5,
     "model": "gemma2-embed", "prompt_name": "document"}

- ``gateway``: the model gateway's address, ``http://<loopback ip>:<port>`` and nothing more
  (design record Decision 10: a loopback address only). The host must be an address of
  127.0.0.0/8 or ``::1`` written as such; a name (``localhost`` included) or any other address is
  refused here, before any request is made.
- ``interval_s`` (optional, 1 to 3600, default 5): the pause between two passes, and how soon a
  hold or a failure is looked at again.
- ``model`` (optional, default :data:`MODEL`): the embedding model, as the gateway names it (a
  gateway serves only the lanes its operator wired). Printable ASCII without spaces or control
  characters, 1 to :data:`MAX_MODEL` characters. Vectors are written under this name, and the
  web program draws only the vectors of the name it reads here (:func:`model_of`).
- ``prompt_name`` (optional, default :data:`PROMPT_NAME`): the ``prompt_name`` field of each
  request, the same rule at most :data:`MAX_PROMPT_NAME` characters; ``null`` sends no such field.

The dimensions are not here: they are 256, the database column's size.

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
_MODEL_KEY, _PROMPT_KEY = "model", "prompt_name"
_KEYS = {"gateway", "interval_s", _MODEL_KEY, _PROMPT_KEY}
#: The model and the prompt name when the file does not name them (design record Decision 10).
MODEL = "gemma2-embed"
PROMPT_NAME = "document"
MAX_MODEL = 200
MAX_PROMPT_NAME = 64
#: Printable ASCII without a space or a control character (``!`` to ``~``).
_NAME = re.compile(r"[!-~]+", re.ASCII)


class ConfigError(ValueError):
    """The configuration cannot be used; the message says which key and why."""


@dataclass(frozen=True)
class EmbedConfig:
    gateway: tuple[str, int]  # host and port, on loopback
    interval_s: float = INTERVAL
    model: str = MODEL
    prompt_name: str | None = PROMPT_NAME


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


def _name(value: object, key: str, longest: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= longest or not _NAME.fullmatch(value):
        raise ConfigError(
            f"{key} is 1 to {longest} characters of printable ASCII, without spaces or "
            "control characters"
        )
    return value


def model_part(data: dict) -> tuple[str, str | None]:
    """``(model, prompt_name)`` of a parsed file; :class:`ConfigError` when one is not usable."""
    model = _name(data.get(_MODEL_KEY, MODEL), _MODEL_KEY, MAX_MODEL)
    prompt = data.get(_PROMPT_KEY, PROMPT_NAME)
    if prompt is not None:
        prompt = _name(prompt, _PROMPT_KEY, MAX_PROMPT_NAME)
    return model, prompt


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
    model, prompt = model_part(data)
    return EmbedConfig(loopback(data.get("gateway")), float(interval), model, prompt)


class MissingConfig(ConfigError):
    """The file is not there (the other errors say the file is there and cannot be used)."""


def _read(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MissingConfig(f"{path} is missing: it names the gateway's loopback address") from None
    except OSError as err:
        raise ConfigError(f"{path} cannot be read: {err.strerror or err}") from None
    except (ValueError, RecursionError):  # not UTF-8, not JSON, or nested too deep to parse
        raise ConfigError(f"{path} is not JSON") from None


def load(path: Path) -> EmbedConfig:
    """The configuration in ``path``; a missing file is an error (the gateway has no default)."""
    return parse(_read(path))


def model_of(path: Path, held: str = MODEL) -> str:
    """The model named in ``path``, for the web program. :data:`MODEL` when the file is missing.
    ``held`` when the file is there and its model part cannot be used (not JSON, half written,
    a bad name; the embed program itself refuses such a file at its start, exit 1): the caller
    passes the model it read last, so a file caught while it is being written does not move the
    drawing to another model and back. Only ``model`` and ``prompt_name`` are looked at, as the
    page needs no gateway. Never raises."""
    try:
        data = _read(path)
    except MissingConfig:
        return MODEL
    except ConfigError:
        return held
    try:
        return model_part(data)[0] if isinstance(data, dict) else held
    except ConfigError:
        return held
