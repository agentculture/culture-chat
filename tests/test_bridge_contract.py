"""The vendored control API 4.0 schemas: the same bytes as culture-agents, and they validate.

When the culture-agents checkout holding those schemas is on the machine
(``$CULTURE_CHAT_AGENTS_CONTRACT``, else the culture-agents `d3-review-fix` worktree beside this
repository's worktrees), every vendored file must be identical to its source, and
every culture-agents fixture of those files must validate (or fail) with
culture-chat's own validator. Without the checkout these tests skip and say so.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from culture_chat.bridge import contract
from culture_chat.protocol import schema_subset as ss

REPO = Path(__file__).resolve().parent.parent
_CANDIDATES = (REPO.parent.parent / ".worktrees.culture-agents" / "d3-review-fix" / "contract",)


def source_contract() -> Path | None:
    given = os.environ.get("CULTURE_CHAT_AGENTS_CONTRACT")
    candidates = (Path(given),) if given else _CANDIDATES
    for path in candidates:
        if (path / "common.json").is_file():
            return path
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


def test_the_vendored_files_equal_the_culture_agents_source():
    source = _need_source()
    api = json.loads((source / "api.json").read_text(encoding="utf-8"))
    assert api["api_version"] == contract.API_VERSION
    for name in contract.FILES:
        mine = (contract.schema_dir() / name).read_bytes()
        assert mine == (source / name).read_bytes(), f"{name} differs from {source / name}"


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
