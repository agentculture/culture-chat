"""The web program's configuration: the page's public name and whether a proof is on.

The operator writes it as a JSON file (``<state>/web.json`` unless ``--config`` names another),
holding no secret::

    {"public_name": "chat.example.com", "proof": "private_network"}

- ``public_name``: the name the page is reached by, a host name with an optional port. Every
  changing request and every event stream must carry ``Origin: https://<public_name>`` and
  ``Host: <public_name>``; every page must carry that Host. The whole value must be the name (no
  trailing newline or space), and ``:443`` is refused: browsers drop the default port from
  ``Origin`` and ``Host``, so a name with it would refuse every request.
- ``proof``: ``private_network`` turns sign-in by the private network proxy's statement of the
  user on. Absent or ``null``: sign-in is off and every personal route is refused. It is the
  only proof built; the password proof is planned (D6), and naming it is an error.
- ``stream_buffer`` (optional): the most bytes of events held for one event stream whose
  reader is behind, 4096 to 4 MiB (default 1 MiB); past it the stream is closed.
- ``operators`` (optional): the people (lowercase emails, at most 32) the page treats as the
  operator: only they see "Compact now" and may ask for a compaction from the page (design
  record Decision 11: the operator may ask, a person who is not the operator may not). Empty by
  default, so nobody may ask from the page; the operator still asks with the CLI.

A missing file is the default: sign-in off. The account and its secret come from the
environment (``CULTURE_CHAT_AGENT``, ``CULTURE_CHAT_CREDENTIAL``; in a service, ``web.env``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

PROOFS = ("private_network",)
STREAM_BUFFER = 1024 * 1024
STREAM_BUFFER_RANGE = (4096, 4 * 1024 * 1024)
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_NAME = re.compile(rf"{_LABEL}(?:\.{_LABEL})*(?::[1-9][0-9]{{0,4}})?")
_KEYS = {"public_name", "proof", "stream_buffer", "operators", "forwarded_host"}
MOST_OPERATORS = 32


class ConfigError(ValueError):
    """The configuration cannot be used; the message says which key and why."""


@dataclass(frozen=True)
class WebConfig:
    public_name: str | None = None
    proof: str | None = None
    stream_buffer: int = STREAM_BUFFER
    operators: frozenset[str] = frozenset()
    #: The proxy replaces ``X-Forwarded-Host`` with the browser's Host (``guard.py``).
    forwarded_host: bool = False

    @property
    def origin(self) -> str | None:
        """The one Origin a changing request may carry."""
        return f"https://{self.public_name}" if self.public_name else None

    @property
    def sign_in_on(self) -> bool:
        return self.proof is not None


def parse(data: object) -> WebConfig:
    """A :class:`WebConfig` from the decoded JSON; :class:`ConfigError` names what is wrong."""
    if not isinstance(data, dict):
        raise ConfigError("the configuration is a JSON object")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise ConfigError(f"unknown keys: {', '.join(unknown)}")
    name = data.get("public_name")
    if name is not None and (not isinstance(name, str) or not _NAME.fullmatch(name)):
        raise ConfigError("public_name is a lower-case host name with an optional port")
    if name is not None and name.endswith(":443"):
        raise ConfigError(
            "public_name must not name port 443: browsers drop the default port from Origin "
            "and Host, so every request would be refused; write the name without :443"
        )
    proof = data.get("proof")
    if proof is not None and proof not in PROOFS:
        raise ConfigError(f"proof is null or one of {', '.join(PROOFS)} (the only proof built)")
    if proof is not None and name is None:
        raise ConfigError("a proof needs public_name, the name the page is reached by")
    buffer = data.get("stream_buffer", STREAM_BUFFER)
    low, high = STREAM_BUFFER_RANGE
    if isinstance(buffer, bool) or not isinstance(buffer, int) or not low <= buffer <= high:
        raise ConfigError(f"stream_buffer is a number of bytes from {low} to {high}")
    forwarded = data.get("forwarded_host", False)
    if not isinstance(forwarded, bool):
        raise ConfigError("forwarded_host is true or false")
    return WebConfig(name, proof, buffer, _operators(data.get("operators", [])), forwarded)


def _operators(value: object) -> frozenset[str]:
    from culture_chat.protocol.contract import is_valid

    def email(item: object) -> bool:
        return isinstance(item, str) and is_valid("common.json#/$defs/email", item)

    if not isinstance(value, list) or len(value) > MOST_OPERATORS or not all(map(email, value)):
        raise ConfigError(
            f"operators is a list of at most {MOST_OPERATORS} lowercase email addresses"
        )
    return frozenset(value)


def load(path: Path) -> WebConfig:
    """The configuration in ``path``; a missing file is the default (sign-in off)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return WebConfig()
    except OSError as err:
        raise ConfigError(f"cannot read {path}: {err.strerror or err}") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise ConfigError(f"{path} is not JSON") from None
    try:
        return parse(data)
    except ConfigError as err:
        raise ConfigError(f"{path}: {err}") from None
