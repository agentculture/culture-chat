"""The vendored control API 4.0 schemas: the same as culture-agents at 4.0, and they validate.

When ``$CULTURE_CHAT_AGENTS_CONTRACT`` names the ``contract/`` directory of the
culture-agents checkout holding those schemas, every vendored file must be identical
to its source (a newer MINOR of the same MAJOR may differ in prose only, see the
test), and every culture-agents fixture of those files must validate (or fail) with
culture-chat's own validator. Without it these tests skip and say so.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from culture_chat.bridge import contract
from culture_chat.protocol import schema_subset as ss


def source_contract() -> Path | None:
    given = os.environ.get("CULTURE_CHAT_AGENTS_CONTRACT")
    if given and (Path(given) / "common.json").is_file():
        return Path(given)
    return None


def _need_source() -> Path:
    found = source_contract()
    if found is None:
        pytest.skip(
            "NOT VERIFIED: no culture-agents contract checkout here; set "
            "CULTURE_CHAT_AGENTS_CONTRACT to its contract/ directory to compare"
        )
    return found


def test_the_vendored_files_are_exactly_the_ones_the_bridge_loads():
    on_disk = sorted(p.name for p in contract.schema_dir().glob("*.json"))
    assert on_disk == sorted(contract.FILES)
    readme = (contract.schema_dir() / "README.md").read_text(encoding="utf-8")
    assert f"commit `{contract.SOURCE_COMMIT}`" in readme
    for name in contract.FILES:
        assert f"`{name}`" in readme


def test_every_ref_resolves_inside_the_vendored_set():
    for target in contract.TARGETS.values():
        contract._validator(target)  # raises UnresolvableRef on a missing file
    for name in contract.FILES:
        doc = json.loads((contract.schema_dir() / name).read_text(encoding="utf-8"))
        stack = [doc]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                ref = node.get("$ref")
                if isinstance(ref, str) and ref.split("#")[0]:
                    assert ref.split("#")[0] in contract.FILES, (name, ref)
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)


def test_the_vendored_schemas_use_only_keywords_the_validator_implements():
    for name in contract.FILES:
        doc = json.loads((contract.schema_dir() / name).read_text(encoding="utf-8"))
        stack: list = [(doc, "")]
        while stack:
            node, parent = stack.pop()
            if isinstance(node, dict):
                names_map = parent in ("properties", "$defs", "patternProperties")
                for key, value in node.items():
                    if not names_map and parent not in ("enum", "const"):
                        assert key in ss.SUPPORTED, (name, key)
                    stack.append((value, key))
            elif isinstance(node, list):
                stack.extend((item, parent) for item in node)


def _without_prose(node):
    """The same JSON with every ``description`` text removed: what validates, not how it is said.

    Only a ``description`` whose value is a string is prose. A property that is itself
    named ``description`` (a question's choice has one) has a schema as its value, and
    that schema is kept and compared.
    """
    if isinstance(node, dict):
        return {
            k: _without_prose(v)
            for k, v in node.items()
            if not (k == "description" and isinstance(v, str))
        }
    if isinstance(node, list):
        return [_without_prose(v) for v in node]
    return node


def _minor(version: str) -> tuple[int, int]:
    major, minor = version.split(".")
    return int(major), int(minor)


def test_the_vendored_files_equal_the_culture_agents_source():
    """The vendored files are the 4.0 schemas, pinned to ``SOURCE_COMMIT`` on purpose.

    Against a 4.0 checkout every file must be byte for byte the same. Against a checkout
    of a newer MINOR of the same MAJOR (the bridge serves such a core), a file may differ
    in its prose only (``description``, for example ``version.json`` naming the version its
    core reports); every keyword that decides what validates must still be identical, so
    a 4.x contract that changed a shape the bridge validates fails here.
    """
    source = _need_source()
    api = json.loads((source / "api.json").read_text(encoding="utf-8"))
    ours, theirs = _minor(contract.API_VERSION), _minor(api["api_version"])
    assert theirs[0] == ours[0], api["api_version"]
    assert theirs >= ours, api["api_version"]
    for name in contract.FILES:
        mine = (contract.schema_dir() / name).read_bytes()
        other = (source / name).read_bytes()
        if theirs == ours:
            assert mine == other, f"{name} differs from {source / name}"
        elif mine != other:
            assert _without_prose(json.loads(mine)) == _without_prose(
                json.loads(other)
            ), f"{name} differs from {source / name} in more than its prose"


def _fixtures(source: Path, kind: str) -> list[Path]:
    stems = {name.removesuffix(".json") for name in contract.FILES}
    return [
        p for p in sorted((source / "fixtures" / kind).glob("*/*.json")) if p.parent.name in stems
    ]


def _target(path: Path) -> str:
    target = path.name.split(".", 1)[0]
    stem = path.parent.name
    return f"{stem}.json" if target == "root" else f"{stem}.json#/$defs/{target}"


def test_every_culture_agents_fixture_of_these_files_validates_or_fails_as_named():
    source = _need_source()
    valid, invalid = _fixtures(source, "valid"), _fixtures(source, "invalid")
    assert len(valid) > 50
    assert len(invalid) > 50
    for path in valid:
        instance = json.loads(path.read_text(encoding="utf-8"))
        assert contract.problems(_target(path), instance) == [], path.name
    for path in invalid:
        instance = json.loads(path.read_text(encoding="utf-8"))
        assert contract.problems(_target(path), instance) != [], path.name


def test_a_property_named_description_is_not_treated_as_prose():
    """A changed schema of a property named ``description`` must not be hidden as prose."""
    before = {"properties": {"description": {"type": "string", "description": "text"}}}
    after = {"properties": {"description": {"type": "integer", "description": "other text"}}}
    reworded = {"properties": {"description": {"type": "string", "description": "new words"}}}
    assert _without_prose(before) != _without_prose(after)
    assert _without_prose(before) == _without_prose(reworded)
