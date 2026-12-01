"""Event ids, epochs, the display-order key and the duplicate digest (protocol v1)."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from typing import Any, NamedTuple

# ``\Z``, not ``$``: Python's ``$`` also matches before a final newline (ECMA-262's does not).
NODE_RE = re.compile(r"^[a-z0-9]{1,32}\Z")
ID_RE = re.compile(r"^([a-z0-9]{1,32})\.([0-7][0-9A-HJKMNP-TV-Z]{25})\.([1-9]\d{0,15})\Z", re.ASCII)
MAX_SEQ = 2**53 - 1
SIGNING_PREFIX = b"culture-chat-event-v1\n"
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


class ParsedId(NamedTuple):
    node: str
    epoch: str
    seq: int


def parse_id(event_id: Any) -> ParsedId:
    """Split ``<node>.<epoch>.<seq>``; raise ``ValueError`` for anything else."""
    match = ID_RE.match(event_id) if isinstance(event_id, str) else None
    if not match or int(match.group(3)) > MAX_SEQ:
        raise ValueError(f"not an event id: {event_id!r}")
    return ParsedId(match.group(1), match.group(2), int(match.group(3)))


def new_epoch(now_ms: int | None = None) -> str:
    """A ULID: 48 bits of time and 80 random bits, 26 Crockford base32 characters."""
    millis = int(time.time() * 1000) if now_ms is None else now_ms
    value = (millis << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def order_key(event: dict[str, Any]) -> str:
    """The display-order key as one string that sorts like the protocol's tuple.

    (hlc.wall_ms, hlc.logical, node, epoch, seq): numbers are zero-padded so a
    string compare is a numeric compare, and a node name holds no ``.``, so a
    shorter node name sorts first exactly as a string compare of the name does.
    """
    pid = parse_id(event["id"])
    hlc = event["hlc"]
    return f"{hlc['wall_ms']:016d}.{hlc['logical']:010d}.{pid.node}.{pid.epoch}.{pid.seq:016d}"


def signing_input(event: dict[str, Any]) -> bytes:
    """The bytes the origin signed: the prefix, then the event without ``sig``."""
    body = {k: v for k, v in event.items() if k != "sig"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return SIGNING_PREFIX + text.encode("utf-8")


def content_digest(event: dict[str, Any]) -> str:
    """SHA-256 of the signing input: what "the same content" means for a duplicate."""
    return hashlib.sha256(signing_input(event)).hexdigest()


def raw_json(event: dict[str, Any]) -> str:
    """The event as stored: the whole event, signature included, in the same canonical form."""
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
