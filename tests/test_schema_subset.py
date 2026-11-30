"""The test-only validator rejects what it claims to check (``tests/schema_subset.py``)."""

from __future__ import annotations

import pytest

from culture_chat.protocol import schema_subset as ss

BASE = "https://culture.dev/contract/chat/"

DEFS = {
    "$id": BASE + "defs.json",
    "$defs": {"node": {"type": "string", "pattern": "^[a-z0-9]{1,32}$"}},
}
ROOT = {
    "$id": BASE + "root.json",
    "type": "object",
    "additionalProperties": False,
    "required": ["node", "n"],
    "properties": {
        "node": {"$ref": "defs.json#/$defs/node"},
        "n": {"type": "integer", "minimum": 1, "maximum": 9},
        "tags": {"type": "array", "items": {"type": "string"}, "uniqueItems": True, "maxItems": 2},
        "kind": {"enum": ["a", "b"]},
        "pick": {"oneOf": [{"const": 1}, {"type": "string"}]},
        "opts": {
            "type": "object",
            "additionalProperties": False,
            "minProperties": 1,
            "properties": {"x": {"type": "boolean"}, "y": {"type": "boolean"}},
            "not": {"required": ["x", "y"]},
        },
    },
}


def _errors(instance):
    reg = ss.Registry({"defs.json": DEFS, "root.json": ROOT})
    return {e.keyword for e in ss.Validator(reg, "root.json", BASE + "x").errors(instance)}


def test_a_conforming_instance_has_no_errors():
    assert _errors({"node": "thor", "n": 3, "tags": ["a"], "pick": 1, "opts": {"x": True}}) == set()


@pytest.mark.parametrize(
    "instance, keyword",
    [
        ({"n": 3}, "required"),
        ({"node": "thor", "n": 3, "extra": 1}, "additionalProperties"),
        ({"node": "Thor", "n": 3}, "pattern"),
        ({"node": "thor", "n": True}, "type"),
        ({"node": "thor", "n": 0}, "minimum"),
        ({"node": "thor", "n": 10}, "maximum"),
        ({"node": "thor", "n": 3, "tags": ["a", "a"]}, "uniqueItems"),
        ({"node": "thor", "n": 3, "tags": ["a", "b", "c"]}, "maxItems"),
        ({"node": "thor", "n": 3, "kind": "c"}, "enum"),
        ({"node": "thor", "n": 3, "pick": 2}, "oneOf"),
        ({"node": "thor", "n": 3, "opts": {}}, "minProperties"),
        ({"node": "thor", "n": 3, "opts": {"x": True, "y": False}}, "not"),
    ],
)
def test_each_keyword_rejects_a_planted_fault(instance, keyword):
    assert keyword in _errors(instance)


def test_true_is_not_the_integer_one_for_const():
    assert "oneOf" in _errors({"node": "thor", "n": 3, "pick": True})


def test_an_unknown_ref_raises():
    reg = ss.Registry({"defs.json": DEFS})
    with pytest.raises(ss.UnresolvableRef):
        ss.Validator(reg, "defs.json#/$defs/missing", BASE + "x")
