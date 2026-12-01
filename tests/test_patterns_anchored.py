"""Anchored patterns behave as ECMA-262 (JSON Schema) does: ``$`` is the end of the string.

Python's ``$`` also matches before a final newline; a name, an id or a signature with a
trailing newline must still be refused. An unanchored schema pattern keeps search
semantics (it may match anywhere).
"""

from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from culture_chat.client import ChatError
from culture_chat.protocol import schema_subset as ss
from culture_chat.protocol.contract import problems
from culture_chat.server.accounts import MESH_ID, Accounts
from culture_chat.server.keys import NodeKey
from culture_chat.store.ids import NODE_RE, new_epoch, parse_id
from tests.server_support import connect, running_node

BASE = "https://culture.dev/contract/chat/"


def _keywords(schema: dict, instance) -> set[str]:
    reg = ss.Registry({"s.json": dict(schema, **{"$id": BASE + "s.json"})})
    return {e.keyword for e in ss.Validator(reg, "s.json", BASE + "x").errors(instance)}


@pytest.mark.parametrize(
    ("pattern", "value", "ok"),
    [
        ("^[a-z]{1,4}$", "abc", True),
        ("^[a-z]{1,4}$", "abc\n", False),
        ("[$]x$", "$x", True),
        ("a\\$", "a$", True),
        ("a\\$", "a", False),
        ("b", "abc", True),  # unanchored: search, not match
        ("^b", "abc", False),
        ("c$", "abc\n", False),
        ("^(x|y)$", "y\n", False),
    ],
)
def test_pattern_keyword_follows_ecma_anchors(pattern: str, value: str, ok: bool) -> None:
    assert ("pattern" not in _keywords({"type": "string", "pattern": pattern}, value)) is ok


def test_pattern_properties_follow_ecma_anchors() -> None:
    schema = {
        "type": "object",
        "patternProperties": {"^k[0-9]$": {"type": "integer"}},
        "additionalProperties": False,
    }
    assert not _keywords(schema, {"k1": 1})
    assert "additionalProperties" in _keywords(schema, {"k1\n": 1})


def test_a_room_name_with_a_trailing_newline_is_refused_by_the_node() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            with pytest.raises(ChatError) as caught:
                alice.create_room("general\n")
            assert caught.value.code == "invalid"


def test_a_mesh_id_with_a_trailing_newline_is_refused(tmp_path) -> None:
    assert not MESH_ID.match("thor-alice\n")
    assert not NODE_RE.match("thor\n")
    accounts = Accounts(tmp_path / "accounts.json")
    with pytest.raises(ValueError):
        accounts.add("thor-alice\n")
    hello = {"frame": "hello", "protocol": 1, "as": {"kind": "agent", "id": "thor-a\n"}}
    assert problems("client.json#/$defs/hello", dict(hello, credential="s" * 20))


def _signed_event() -> tuple[NodeKey, dict]:
    key = NodeKey(Ed25519PrivateKey.generate())
    event = {
        "v": 1,
        "id": f"thor.{new_epoch()}.1",
        "type": "node.start",
        "hlc": {"wall_ms": 1, "logical": 0},
        "sender": {"kind": "node", "node": "thor"},
        "data": {"software": "x"},
    }
    event["sig"] = key.sign(event)
    return key, event


def test_an_event_id_with_a_trailing_newline_is_refused() -> None:
    _, event = _signed_event()
    with pytest.raises(ValueError):
        parse_id(event["id"] + "\n")
    assert problems("event.json", dict(event, id=event["id"] + "\n"))


def test_a_signature_with_a_trailing_newline_is_refused() -> None:
    key, event = _signed_event()
    assert NodeKey.verify(key.public_b64, event)
    tampered = dict(event, sig=event["sig"] + "\n")
    assert problems("event.json", tampered)
    assert not NodeKey.verify(key.public_b64, tampered)


def test_a_signature_with_characters_outside_base64_is_refused() -> None:
    key, event = _signed_event()
    raw = event["sig"][len("ed25519:") :]
    spaced = dict(event, sig="ed25519:" + raw[:10] + " " + raw[10:])
    assert not NodeKey.verify(key.public_b64, spaced)
    assert base64.b64decode(raw, validate=True)
