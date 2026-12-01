"""A JSON Schema (draft 2020-12) validator for the subset ``contract/`` uses.

Standard library only. The contract tests validate the fixtures with it, and
the server validates every frame and event it reads or creates with it
(:mod:`culture_chat.protocol.contract`). There is no ``jsonschema`` dependency.

It implements exactly the keywords in :data:`SUPPORTED`. ``tests/test_contract.py``
fails when a schema uses any other keyword, so a keyword can never be silently
ignored. ``allOf``, ``anyOf``, ``if``/``then``/``else`` and ``patternProperties``
are used only by the culture-agents control API schemas that the run bridge
vendors (``culture_chat/bridge/agents_contract/``). Annotation keywords
(``title``, ``description``, ``$comment``) carry no assertion and are accepted.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field
from typing import Any

#: Keywords that assert something, all implemented below.
ASSERTIONS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "minProperties",
        "maxProperties",
        "const",
        "enum",
        "pattern",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
        "oneOf",
        "not",
        "$ref",
        "allOf",
        "anyOf",
        "if",
        "then",
        "else",
        "patternProperties",
    }
)

#: Keywords that structure or annotate a schema and assert nothing.
STRUCTURAL = frozenset({"$schema", "$id", "$defs", "title", "description", "$comment"})

SUPPORTED = ASSERTIONS | STRUCTURAL

_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


class UnresolvableRef(LookupError):
    """A ``$ref`` that names no schema in the registry."""


@dataclass
class Error:
    """One failed assertion: the keyword, where in the instance, and why."""

    keyword: str
    path: tuple
    message: str
    context: list[Error] = field(default_factory=list)


class Registry:
    """Schemas by ``$id``; resolves ``$ref`` values relative to a base id."""

    def __init__(self, schemas: dict[str, dict]):
        self._by_id = {schema["$id"]: schema for schema in schemas.values()}

    def resolve(self, ref: str, base: str) -> tuple[Any, str]:
        """Return (subschema, its document's id) for ``ref`` read against ``base``."""
        doc_part, _, pointer = ref.partition("#")
        doc_id = base if not doc_part else base.rsplit("/", 1)[0] + "/" + doc_part
        if doc_id not in self._by_id:
            raise UnresolvableRef(f"{ref!r} from {base!r}")
        node: Any = self._by_id[doc_id]
        for token in [t for t in pointer.split("/") if t]:
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, dict) or token not in node:
                raise UnresolvableRef(f"{ref!r} from {base!r}")
            node = node[token]
        return node, doc_id


class Validator:
    """Validate instances against one schema of a :class:`Registry`."""

    def __init__(self, registry: Registry, ref: str, base: str):
        self.registry = registry
        self.schema, self.base = registry.resolve(ref, base)

    def errors(self, instance: Any) -> list[Error]:
        return _check(instance, self.schema, self.base, self.registry, ())

    def validate(self, instance: Any) -> None:
        found = self.errors(instance)
        if found:
            raise AssertionError(f"{found[0].keyword}: {found[0].message} at {found[0].path}")


def walk(errors: list[Error]):
    """Every error, including those nested under ``oneOf`` and ``not``."""
    for err in errors:
        yield err
        yield from walk(err.context)


def _check(value: Any, schema: Any, base: str, reg: Registry, path: tuple) -> list[Error]:
    if not isinstance(schema, dict):
        raise TypeError(f"schema at {path} is not an object")
    errors: list[Error] = []
    if "$ref" in schema:
        target, target_base = reg.resolve(schema["$ref"], base)
        errors += _check(value, target, target_base, reg, path)
    if "type" in schema and not _type_ok(value, schema["type"]):
        errors.append(Error("type", path, f"{value!r} is not of type {schema['type']!r}"))
        return errors
    errors += _check_literals(value, schema, path)
    if isinstance(value, str):
        errors += _check_string(value, schema, path)
    if isinstance(value, int) and not isinstance(value, bool):
        errors += _check_integer(value, schema, path)
    if isinstance(value, dict):
        errors += _check_object(value, schema, base, reg, path)
    if isinstance(value, list):
        errors += _check_array(value, schema, base, reg, path)
    if "oneOf" in schema:
        errors += _check_one_of(value, schema["oneOf"], base, reg, path)
    if "not" in schema and not _check(value, schema["not"], base, reg, path):
        errors.append(Error("not", path, f"{value!r} matches a schema it must not match"))
    errors += _check_combinators(value, schema, base, reg, path)
    return errors


def _check_literals(value: Any, schema: dict, path: tuple) -> list[Error]:
    """``const`` and ``enum``."""
    errors = []
    if "const" in schema and not _same(value, schema["const"]):
        errors.append(Error("const", path, f"{value!r} is not {schema['const']!r}"))
    if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
        errors.append(Error("enum", path, f"{value!r} is not one of {schema['enum']!r}"))
    return errors


def _check_combinators(value: Any, schema: dict, base: str, reg: Registry, path: tuple) -> list:
    """``allOf``, ``anyOf`` and ``if``/``then``/``else``."""
    errors = []
    for option in schema.get("allOf", []):
        found = _check(value, option, base, reg, path)
        if found:
            errors.append(Error("allOf", path, f"{value!r} fails an allOf option", found))
    if "anyOf" in schema:
        results = [_check(value, option, base, reg, path) for option in schema["anyOf"]]
        if all(results):
            nested = [err for found in results for err in found]
            errors.append(Error("anyOf", path, f"{value!r} matches no anyOf option", nested))
    if "if" in schema:
        branch = "then" if not _check(value, schema["if"], base, reg, path) else "else"
        if branch in schema:
            found = _check(value, schema[branch], base, reg, path)
            if found:
                errors.append(Error(branch, path, f"{value!r} fails the {branch} branch", found))
    return errors


@functools.lru_cache(maxsize=512)
def ecma_pattern(pattern: str) -> re.Pattern[str]:
    """A schema ``pattern`` compiled so that ``search`` behaves as ECMA-262 does.

    JSON Schema patterns are ECMA-262 regular expressions, unanchored unless they
    say ``^`` or ``$``. Python's ``$`` also matches just before a final newline; ECMA's
    (without the multiline flag) only at the end of the string. So each ``$`` outside
    a character class and not escaped becomes ``\\Z``; everything else is kept.
    """
    out, in_class, i = [], False, 0
    while i < len(pattern):
        char = pattern[i]
        if char == "\\":
            out.append(pattern[i : i + 2])
            i += 2
            continue
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        out.append("\\Z" if char == "$" and not in_class else char)
        i += 1
    return re.compile("".join(out))


def _type_ok(value: Any, wanted: str | list[str]) -> bool:
    names = [wanted] if isinstance(wanted, str) else wanted
    return any(_TYPES[name](value) for name in names)


def _same(a: Any, b: Any) -> bool:
    """JSON equality: ``True`` is not ``1``."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return type(a) is type(b) and a == b


def _check_string(value: str, schema: dict, path: tuple) -> list[Error]:
    errors = []
    if "minLength" in schema and len(value) < schema["minLength"]:
        errors.append(Error("minLength", path, f"{value!r} is shorter than {schema['minLength']}"))
    if "maxLength" in schema and len(value) > schema["maxLength"]:
        errors.append(Error("maxLength", path, f"string longer than {schema['maxLength']}"))
    if "pattern" in schema and not ecma_pattern(schema["pattern"]).search(value):
        errors.append(Error("pattern", path, f"{value!r} does not match {schema['pattern']!r}"))
    return errors


def _check_integer(value: int, schema: dict, path: tuple) -> list[Error]:
    errors = []
    if "minimum" in schema and value < schema["minimum"]:
        errors.append(Error("minimum", path, f"{value} is less than {schema['minimum']}"))
    if "maximum" in schema and value > schema["maximum"]:
        errors.append(Error("maximum", path, f"{value} is more than {schema['maximum']}"))
    return errors


def _check_object(value: dict, schema: dict, base: str, reg: Registry, path: tuple) -> list[Error]:
    errors = []
    for name in schema.get("required", []):
        if name not in value:
            errors.append(Error("required", path, f"{name!r} is a required property"))
    props = schema.get("properties", {})
    patterns = schema.get("patternProperties", {})
    for name, item in value.items():
        matched = [sub for pattern, sub in patterns.items() if ecma_pattern(pattern).search(name)]
        for sub in matched:
            errors += _check(item, sub, base, reg, path + (name,))
        if name in props:
            errors += _check(item, props[name], base, reg, path + (name,))
        elif matched:
            continue
        elif schema.get("additionalProperties") is False:
            errors.append(Error("additionalProperties", path, f"{name!r} is not allowed"))
        elif isinstance(schema.get("additionalProperties"), dict):
            errors += _check(item, schema["additionalProperties"], base, reg, path + (name,))
    if "minProperties" in schema and len(value) < schema["minProperties"]:
        errors.append(Error("minProperties", path, f"fewer than {schema['minProperties']}"))
    if "maxProperties" in schema and len(value) > schema["maxProperties"]:
        errors.append(Error("maxProperties", path, f"more than {schema['maxProperties']}"))
    return errors


def _check_array(value: list, schema: dict, base: str, reg: Registry, path: tuple) -> list[Error]:
    errors = []
    if "items" in schema:
        for index, item in enumerate(value):
            errors += _check(item, schema["items"], base, reg, path + (index,))
    if "minItems" in schema and len(value) < schema["minItems"]:
        errors.append(Error("minItems", path, f"fewer than {schema['minItems']} items"))
    if "maxItems" in schema and len(value) > schema["maxItems"]:
        errors.append(Error("maxItems", path, f"more than {schema['maxItems']} items"))
    if schema.get("uniqueItems"):
        seen: list[Any] = []
        for item in value:
            if any(_same_deep(item, other) for other in seen):
                errors.append(Error("uniqueItems", path, f"{item!r} appears more than once"))
                break
            seen.append(item)
    return errors


def _same_deep(a: Any, b: Any) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_deep(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_deep(x, y) for x, y in zip(a, b))
    return _same(a, b)


def _check_one_of(value: Any, options: list, base: str, reg: Registry, path: tuple) -> list[Error]:
    results = [_check(value, option, base, reg, path) for option in options]
    passing = sum(1 for found in results if not found)
    if passing == 1:
        return []
    nested = [err for found in results for err in found]
    reason = "matches none of" if passing == 0 else f"matches {passing} of"
    return [Error("oneOf", path, f"{value!r} {reason} the oneOf options", nested)]
