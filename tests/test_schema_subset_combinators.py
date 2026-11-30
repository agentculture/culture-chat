"""The validator's keywords for the culture-agents schemas the run bridge vendors.

``allOf``, ``anyOf``, ``if``/``then``/``else`` and ``patternProperties`` are used by
the control API 4.0 schemas (``culture_chat/bridge/agents_contract/``), not by the
chat protocol. Each must reject a planted fault and accept a conforming value.
"""

from __future__ import annotations

import pytest

from culture_chat.protocol import schema_subset as ss

BASE = "https://culture.dev/contract/test/"

ROOT = {
    "$id": BASE + "root.json",
    "type": "object",
    "properties": {
        "both": {"allOf": [{"type": "string"}, {"minLength": 2}]},
        "either": {"anyOf": [{"type": "integer"}, {"type": "string", "pattern": "^x"}]},
        "named": {
            "type": "object",
            "additionalProperties": False,
            "patternProperties": {"^[a-z]+$": {"type": "string", "maxLength": 3}},
        },
        "state": {"enum": ["ok", "failed"]},
        "error": {"type": ["string", "null"]},
    },
    "if": {"required": ["state"], "properties": {"state": {"const": "failed"}}},
    "then": {"required": ["error"], "properties": {"error": {"type": "string"}}},
    "else": {"properties": {"error": {"type": "null"}}},
}


def _keywords(instance):
    reg = ss.Registry({"root.json": ROOT})
    found = ss.Validator(reg, "root.json", BASE + "x").errors(instance)
    return {e.keyword for e in ss.walk(found)}, {e.keyword for e in found}


def test_a_conforming_instance_has_no_errors():
    nested, _ = _keywords(
        {"both": "ab", "either": "xy", "named": {"a": "abc"}, "state": "ok", "error": None}
    )
    assert nested == set()
    assert _keywords({"state": "failed", "error": "boom", "either": 3}) == (set(), set())


@pytest.mark.parametrize(
    "instance, top, nested",
    [
        ({"both": "a"}, "allOf", "minLength"),
        ({"both": 1}, "allOf", "type"),
        ({"either": "y"}, "anyOf", "pattern"),
        ({"named": {"a": "abcd"}}, "maxLength", "maxLength"),
        ({"named": {"A": "x"}}, "additionalProperties", "additionalProperties"),
        ({"state": "failed"}, "then", "required"),
        ({"state": "failed", "error": None}, "then", "type"),
        ({"state": "ok", "error": "x"}, "else", "type"),
        ({"error": "x"}, "else", "type"),
    ],
)
def test_each_keyword_rejects_a_planted_fault(instance, top, nested):
    all_keywords, top_keywords = _keywords(instance)
    assert top in top_keywords
    assert nested in all_keywords


def test_if_without_else_passes_when_the_condition_fails():
    schema = {"$id": BASE + "s.json", "if": {"const": 1}, "then": {"const": 2}}
    reg = ss.Registry({"s.json": schema})
    assert ss.Validator(reg, "s.json", BASE + "x").errors(3) == []
    assert ss.Validator(reg, "s.json", BASE + "x").errors(1) != []


def test_the_new_keywords_are_declared_supported():
    for keyword in ("allOf", "anyOf", "if", "then", "else", "patternProperties"):
        assert keyword in ss.SUPPORTED
