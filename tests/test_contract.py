"""Protocol contract: schema well-formedness, the fixture kit, and the document.

Every fixture under ``contract/fixtures/`` is loaded against the schema its
path names (``tests/contract_support.py``). Valid fixtures must validate;
invalid ones must fail, for the one reason their name states.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest

from tests import contract_support as cs
from tests import schema_subset as ss

SCHEMAS = cs.load_schemas()
REG = cs.registry()
VALID = cs.fixtures("valid")
INVALID = cs.fixtures("invalid")

REQUIRED_SCHEMAS = (
    {"common.json", "envelope.json", "event.json"}
    | {f"{t}.json" for t in cs.EVENT_TYPES}
    | set(cs.FRAME_FILES)
)


def _rel(path: Path) -> str:
    return str(path.relative_to(cs.FIXTURES))


# --- schema files -------------------------------------------------------------


def test_every_required_schema_exists():
    assert REQUIRED_SCHEMAS <= set(SCHEMAS), sorted(REQUIRED_SCHEMAS - set(SCHEMAS))


def test_no_schema_file_outside_the_known_set():
    assert set(SCHEMAS) <= REQUIRED_SCHEMAS, sorted(set(SCHEMAS) - REQUIRED_SCHEMAS)


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_schema_declares_draft_and_id(name):
    assert SCHEMAS[name].get("$schema") == cs.DRAFT
    assert SCHEMAS[name].get("$id") == cs.ID_BASE + name


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_schema_uses_only_keywords_the_validator_implements(name):
    assert cs.unsupported_keywords(SCHEMAS[name]) == []


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_every_object_is_closed_except_the_listed_opaque_ones(name):
    assert cs.open_objects(name, SCHEMAS[name]) == []


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_every_ref_resolves(name):
    for ref in cs.refs_in(SCHEMAS[name]):
        REG.resolve(ref, SCHEMAS[name]["$id"])


@pytest.mark.parametrize("event_type", cs.EVENT_TYPES)
def test_event_schema_fixes_its_type_and_version(event_type):
    props = SCHEMAS[f"{event_type}.json"]["properties"]
    assert props["type"] == {"const": event_type}
    assert props["v"] == {"const": 1}


def test_event_root_is_one_of_every_event_type():
    refs = [option["$ref"] for option in SCHEMAS["event.json"]["oneOf"]]
    assert sorted(refs) == sorted(f"{t}.json" for t in cs.EVENT_TYPES)


@pytest.mark.parametrize("name", sorted(cs.FRAME_FILES))
def test_frame_file_defines_every_frame_and_its_root_is_one_of_them(name):
    defs = SCHEMAS[name]["$defs"]
    for frame in cs.FRAME_FILES[name]:
        assert defs[frame]["properties"]["frame"] == {"const": frame}, (name, frame)
    refs = sorted(option["$ref"] for option in SCHEMAS[name]["oneOf"])
    assert refs == sorted(f"#/$defs/{f}" for f in cs.FRAME_FILES[name])


# --- fixtures -----------------------------------------------------------------


def _targets() -> list[str]:
    targets = [f"{t}.json" for t in cs.EVENT_TYPES] + ["envelope.json"]
    for name, frames in cs.FRAME_FILES.items():
        targets += [f"{name}#/$defs/{f}" for f in frames]
    return targets


@pytest.mark.parametrize("target", _targets())
def test_every_event_type_and_frame_has_a_valid_and_an_invalid_fixture(target):
    valid = [p for p in VALID if cs.fixture_target(p) == target]
    invalid = [p for p in INVALID if cs.fixture_target(p) == target]
    assert valid, f"no valid fixture for {target}"
    assert invalid, f"no invalid fixture for {target}"


@pytest.mark.parametrize("path", VALID + INVALID, ids=_rel)
def test_fixture_targets_an_existing_schema(path):
    cs.validator_for(cs.fixture_target(path), REG)


@pytest.mark.parametrize("path", VALID, ids=_rel)
def test_valid_fixture_validates(path):
    errors = cs.validator_for(cs.fixture_target(path), REG).errors(cs.load_json(path))
    assert [(e.keyword, e.path, e.message) for e in errors] == []


@pytest.mark.parametrize("path", INVALID, ids=_rel)
def test_invalid_fixture_is_rejected_for_its_stated_reason(path):
    errors = cs.validator_for(cs.fixture_target(path), REG).errors(cs.load_json(path))
    assert errors, "expected a rejection"
    keyword = cs.fixture_keyword(path)
    assert keyword in {e.keyword for e in ss.walk(errors)}, [(e.keyword, e.message) for e in errors]


@pytest.mark.parametrize("path", INVALID, ids=_rel)
def test_invalid_fixture_fails_for_one_reason_only(path):
    """No top-level error other than the stated keyword, or a ``oneOf`` that holds it."""
    errors = cs.validator_for(cs.fixture_target(path), REG).errors(cs.load_json(path))
    top = {e.keyword for e in errors}
    assert top - {"oneOf"} <= {cs.fixture_keyword(path)}, top


@pytest.mark.parametrize("path", [p for p in VALID if p.parent.name in cs.EVENT_TYPES], ids=_rel)
def test_every_valid_event_also_passes_the_relay_view(path):
    """A relay checks the envelope and event.json; both accept every valid event."""
    event = cs.load_json(path)
    cs.validator_for("envelope.json", REG).validate(event)
    cs.validator_for("event.json", REG).validate(event)


@pytest.mark.parametrize(
    "path", [p for p in VALID if p.parent.name in ("link", "client")], ids=_rel
)
def test_events_inside_valid_link_and_client_frames_are_valid_events(path):
    frame = cs.load_json(path)
    if frame.get("frame") == "event":
        cs.validator_for("event.json", REG).validate(frame["event"])


def test_client_send_data_matches_the_type_schema():
    """A ``send`` frame's data is checked against ``<type>.json#/$defs/data``."""
    sends = [p for p in VALID if p.parent.name == "client" and p.name.startswith("send.")]
    assert sends
    for path in sends:
        frame = cs.load_json(path)
        cs.validator_for(f"{frame['type']}.json#/$defs/data", REG).validate(frame["data"])


def test_validation_needs_no_network_or_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in [v for v in os.environ if v.startswith(("CULTURE", "AGENTIRC"))]:
        monkeypatch.delenv(var)

    def refuse(*_args, **_kwargs):
        raise AssertionError("contract validation tried to open a socket")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    reg = cs.registry()
    for path in VALID:
        cs.validator_for(cs.fixture_target(path), reg).validate(cs.load_json(path))


# --- the protocol document ----------------------------------------------------


def _doc() -> str:
    return cs.PROTOCOL_DOC.read_text(encoding="utf-8")


def test_protocol_document_states_its_status():
    status = [line for line in _doc().splitlines() if line.startswith("Status:")]
    assert status
    assert status[0].startswith(("Status: pending", "Status: approved")), status


@pytest.mark.parametrize("event_type", cs.EVENT_TYPES)
def test_document_states_fields_sender_and_duplicate_rule_for_each_event_type(event_type):
    section = cs.doc_sections(_doc()).get(event_type)
    assert section is not None, f"no '### `{event_type}`' section in {cs.PROTOCOL_DOC.name}"
    for label in ("Fields:", "Who may send:", "Received twice:"):
        assert label in section, (event_type, label)


def test_document_lists_no_event_type_without_a_schema():
    assert set(cs.doc_sections(_doc())) == set(cs.EVENT_TYPES)


def test_document_names_the_epoch_as_the_field_that_prevents_reuse():
    text = _doc()
    assert "`epoch`" in text
    assert "restored" in text
