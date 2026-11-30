"""Every event the node originates is signed by its Ed25519 key, valid, and canonical."""

from __future__ import annotations

import base64
import json
import sqlite3

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from culture_chat.protocol.contract import is_valid
from culture_chat.server.keys import NodeKey
from culture_chat.store import parse_id, signing_input
from tests.server_support import connect, running_node


def _log(node) -> list[dict]:
    db = sqlite3.connect(f"file:{node.state / 'node.db'}?mode=ro", uri=True)
    try:
        return [json.loads(r[0]) for r in db.execute("SELECT raw FROM log ORDER BY position")]
    finally:
        db.close()


def test_every_originated_event_verifies_with_the_node_key_and_validates() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("signed")
            alice.join(room)
            alice.post(room, 'naïve café ✓   "quoted"', mentions=["thor-bob"])
            alice.set_presence("online")
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(node.ready["public_key"]))
        events = _log(node)
        assert events[0]["type"] == "node.start"
        assert parse_id(events[0]["id"]).seq == 1
        assert parse_id(events[0]["id"]).epoch == node.ready["epoch"]
        assert events[0]["sender"] == {"kind": "node", "node": "thor"}
        seqs = [parse_id(e["id"]).seq for e in events]
        assert seqs == list(range(1, len(events) + 1))
        for event in events:
            assert is_valid("event.json", event), event
            sig = base64.b64decode(event["sig"].removeprefix("ed25519:"))
            public.verify(sig, signing_input(event))
        tampered = dict(events[-1], hlc={"wall_ms": 1, "logical": 0})
        signature = base64.b64decode(tampered["sig"][8:])
        message = signing_input(tampered)
        with pytest.raises(InvalidSignature):
            public.verify(signature, message)


def test_node_key_signs_and_verifies(tmp_path) -> None:
    key = NodeKey.load_or_create(tmp_path / "k" / "node.key")
    event = {"v": 1, "id": "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.1", "type": "x.y", "data": {}}
    event["sig"] = key.sign(event)
    assert event["sig"].startswith("ed25519:")
    assert len(event["sig"]) == 96
    assert NodeKey.verify(key.public_b64, event)
    assert not NodeKey.verify(key.public_b64, dict(event, type="x.z"))
    again = NodeKey.load_or_create(tmp_path / "k" / "node.key")
    assert again.public_b64 == key.public_b64


# -- the signing input equals RFC 8785 (JCS) under version 1's limits -------------
#
# The protocol document reasoned this equivalence from both texts and asked the
# server task to test it. ``_jcs`` is an independent serialiser written from RFC
# 8785 section 3.2 for the JSON version 1 allows: objects (keys sorted by UTF-16
# code units), arrays, strings, integers within 2^53 and booleans; no float, no null.


def _jcs_string(text: str) -> str:
    out = ['"']
    for ch in text:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch in "\b\t\n\f\r":
            out.append({"\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}[ch])
        elif code < 0x20:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _jcs(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        assert abs(value) <= 2**53 - 1
        return str(value)
    if isinstance(value, str):
        return _jcs_string(value)
    if isinstance(value, list):
        return "[" + ",".join(_jcs(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return "{" + ",".join(_jcs_string(k) + ":" + _jcs(value[k]) for k in keys) + "}"
    raise TypeError(type(value))


@pytest.mark.parametrize(
    "text",
    [
        "plain",
        'quote " and backslash \\ and slash /',
        "controls \x00\x01\x08\t\n\x0b\x0c\r\x1f\x7f",
        "non-ascii é ✓ 日本 \U0001f600",
        "separators     and bom ﻿",
    ],
)
def test_signing_input_equals_jcs(text: str) -> None:
    event = {
        "v": 1,
        "id": "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.7",
        "type": "message.post",
        "hlc": {"wall_ms": 9007199254740991, "logical": 0},
        "sender": {"kind": "agent", "id": "thor-alice"},
        "room": "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2",
        "data": {"text": text, "mentions": [{"kind": "agent", "id": "thor-bob"}], "Zz": True},
        "sig": "ed25519:" + "A" * 86 + "==",
    }
    body = {k: v for k, v in event.items() if k != "sig"}
    assert signing_input(event) == b"culture-chat-event-v1\n" + _jcs(body).encode("utf-8")
