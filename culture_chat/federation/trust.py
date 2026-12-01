"""The trust list, the peers file and link addresses: local, untracked files kept by the operator.

- ``trust.json`` in the state directory: ``[{"node": "thor", "cert": "<base64 DER>"}]``.
  It names every node this node accepts events from, not only its neighbours
  (protocol "Proving identity across hops"). A running node reads it again
  when it changes (checked every second, and at each connection, event and
  send): adding an entry admits a node, removing it closes that node's link
  at once. A list that gives one name to two keys, or one key to two names,
  is refused.
- ``peers.json``: ``[{"node": "thor", "address": "127.0.0.1:7100"}]``, the
  nodes this node dials. An address is ``<ip>:<port>`` or ``[<ipv6>]:<port>``;
  a host name is refused, so nothing resolves a name (protocol "Transport").
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
from pathlib import Path
from typing import Any

from culture_chat.store.ids import NODE_RE

MAX_FILE = 1024 * 1024
_ADDRESS = re.compile(r"^(?:\[([0-9A-Fa-f:.]+)\]|([0-9.]+)):(\d{1,5})$", re.ASCII)


class TrustError(ValueError):
    """A trust list or peers file that cannot be used; the message says why."""


def parse_address(text: str) -> tuple[str, int]:
    """``127.0.0.1:7100`` or ``[::1]:7100`` -> (host, port); ``ValueError`` for anything else."""
    match = _ADDRESS.match(text or "")
    if not match:
        raise ValueError(f"not <ip>:<port> or [<ipv6>]:<port>: {text!r}")
    host = match.group(1) or match.group(2)
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(f"not an IP address: {host!r}") from None
    if (parsed.version == 6) != bool(match.group(1)):
        raise ValueError(f"an IPv6 address goes in brackets, an IPv4 one does not: {text!r}")
    port = int(match.group(3))
    if not 1 <= port <= 65535:
        raise ValueError(f"not a port: {port}")
    return str(parsed), port


def _read_list(path: Path) -> list[Any]:
    try:
        if path.stat().st_size > MAX_FILE:
            raise TrustError(f"{path} is over 1 MiB")
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as err:
        raise TrustError(f"{path} cannot be read as JSON: {err}") from None
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise TrustError(f"{path} must hold a JSON list of objects")
    return value


def write_list(path: Path, value: list[dict[str, Any]]) -> None:
    """Replace the file atomically (mode 0600)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # two writers never share one
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(value, indent=1) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


class TrustList:
    """Trusted nodes: name -> certificate (DER) -> public key."""

    def __init__(self, entries: list[tuple[str, bytes, str]]):
        self._by_name = {name: (der, key) for name, der, key in entries}
        self._by_der = {der: name for name, der, _ in entries}

    @classmethod
    def from_entries(cls, raw: list[dict[str, Any]]) -> TrustList:
        from culture_chat.federation.certs import public_key_b64

        entries, keys = [], set()
        for item in raw:
            name, cert = item.get("node"), item.get("cert")
            if not isinstance(name, str) or not NODE_RE.match(name):
                raise TrustError(f"not a node name: {name!r}")
            try:
                der = base64.b64decode(str(cert), validate=True)
                key = public_key_b64(der)
            except ValueError as err:  # binascii.Error is a ValueError
                raise TrustError(f"the certificate of {name} is not usable: {err}") from None
            if any(name == e[0] for e in entries):
                raise TrustError(f"the trust list gives {name} two entries")
            if key in keys:
                raise TrustError(f"the trust list gives the key of {name} two names")
            keys.add(key)
            entries.append((name, der, key))
        return cls(entries)

    @classmethod
    def load(cls, path: str | Path) -> TrustList:
        try:
            return cls.from_entries(_read_list(Path(path)))
        except TrustError as err:
            raise TrustError(f"the trust list {path}: {err}") from None

    def names(self) -> list[str]:
        return sorted(self._by_name)

    def ders(self) -> list[bytes]:
        return [der for der, _ in self._by_name.values()]

    def node_of(self, der: bytes | None) -> str | None:
        """The node a peer certificate belongs to: an exact match of the certificate."""
        return self._by_der.get(der) if der else None

    def key_of(self, node: str) -> str | None:
        held = self._by_name.get(node)
        return held[1] if held else None


def read_peers(path: str | Path) -> list[tuple[str, tuple[str, int]]]:
    """The nodes to dial, as (node, (host, port)); ``TrustError`` for a bad file."""
    peers = []
    for item in _read_list(Path(path)):
        name = item.get("node")
        if not isinstance(name, str) or not NODE_RE.match(name):
            raise TrustError(f"not a node name in the peers file: {name!r}")
        try:
            peers.append((name, parse_address(str(item.get("address", "")))))
        except ValueError as err:
            raise TrustError(f"peer {name}: {err}") from None
    return peers
