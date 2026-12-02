"""Every event type and every frame the contract lists has an explicit rule entry (t6).

The contract is read from ``contract/`` itself, not from a list in the code, so a type or a
frame added to a schema without a rule entry fails here. An entry missing from the table
is refused by the node, never allowed.
"""

from __future__ import annotations

import json

import pytest

from culture_chat.federation import link
from culture_chat.server import rules
from culture_chat.server.rules import Asker, Refusal, check
from culture_chat.store import Store
from tests.contract_support import CONTRACT
from tests.server_support import running_node
from tests.store_support import node_start, room_create

NEW_TYPES = {"run.notice", "room.compaction"}
ME = {"kind": "agent", "id": "thor-alice"}


def contract_event_types() -> set[str]:
    """Every event type a schema of the contract fixes with ``properties.type.const``."""
    types = set()
    for path in CONTRACT.glob("*.json"):
        schema = json.loads(path.read_text(encoding="utf-8"))
        const = schema.get("properties", {}).get("type", {}).get("const")
        if isinstance(const, str):
            types.add(const)
    return types


def contract_frames(name: str) -> set[str]:
    """Every frame a frame file of the contract defines (its ``$defs``' ``frame`` const)."""
    schema = json.loads((CONTRACT / name).read_text(encoding="utf-8"))
    return {d["properties"]["frame"]["const"] for d in schema["$defs"].values()}


def missing_rules(types: set[str], client: set[str], link_frames: set[str]) -> list[str]:
    """What has no rule entry: event types, client frames and link frames."""
    return sorted(
        [f"event type {t}" for t in types if t not in rules.EVENT_RULES]
        + [f"client frame {f}" for f in client if f not in rules.CLIENT_FRAMES]
        + [f"link frame {f}" for f in link_frames if f not in link.LINK_FRAMES]
    )


def test_every_event_type_and_frame_the_contract_lists_has_a_rule_entry() -> None:
    found = missing_rules(
        contract_event_types(), contract_frames("client.json"), contract_frames("link.json")
    )
    assert found == []


def test_the_enumeration_fails_for_a_type_or_a_frame_with_no_rule() -> None:
    assert missing_rules(
        {"room.fabricated", "message.post"}, {"rooms_fabricated", "send"}, {"gossip"}
    ) == [
        "client frame rooms_fabricated",
        "event type room.fabricated",
        "link frame gossip",
    ]


def test_the_tables_name_nothing_the_contract_does_not() -> None:
    assert set(rules.EVENT_RULES) == contract_event_types()
    assert set(rules.CLIENT_FRAMES) == contract_frames("client.json")
    assert set(link.LINK_FRAMES) == contract_frames("link.json")


def test_the_contract_has_the_two_new_types_and_a_client_may_ask_for_them() -> None:
    assert NEW_TYPES <= contract_event_types()
    client = json.loads((CONTRACT / "client.json").read_text(encoding="utf-8"))
    assert NEW_TYPES <= set(client["$defs"]["send"]["properties"]["type"]["enum"])


def test_only_a_marked_agent_account_may_ask_for_a_new_type() -> None:
    assert rules.EVENT_RULES["run.notice"].roles == {"agent"}
    assert rules.EVENT_RULES["run.notice"].mark == "bridge"
    assert rules.EVENT_RULES["room.compaction"].roles == {"agent"}
    assert rules.EVENT_RULES["room.compaction"].mark == "compactor"
    assert rules.EVENT_RULES["node.start"].roles == frozenset()  # only the node itself


def test_a_type_without_an_entry_is_refused_not_allowed(tmp_path, monkeypatch) -> None:
    store = Store(tmp_path / "n.db", "thor")
    try:
        store.append(node_start())
        create = room_create(2, scope={"mode": "listed", "nodes": ["thor"]})
        create["sender"] = ME
        store.append(create)
        asker = Asker(ME)
        check(store, "thor", asker, "member.join", create["id"], {})  # allowed with its entry
        monkeypatch.delitem(rules.EVENT_RULES, "member.join")
        for etype in ("member.join", "room.fabricated"):
            with pytest.raises(Refusal) as caught:
                check(store, "thor", asker, etype, create["id"], {})
            assert caught.value.code == "not_permitted"
    finally:
        store.close()


def test_every_frame_a_client_may_send_has_a_handler_and_no_other_does() -> None:
    from culture_chat.server.session import Session

    sendable = {f for f, rule in rules.CLIENT_FRAMES.items() if rule.after_hello}
    assert sendable == {"send", "subscribe", "ping", *rules.QUERY_FRAMES}
    assert set(Session.HANDLERS) == sendable
    assert rules.CLIENT_FRAMES["hello"].sender == "client"  # the first frame only (sign-in)


def test_the_query_frames_are_protocol_2_and_no_guest_may_send_one() -> None:
    assert set(rules.QUERY_FRAMES) == {"rooms", "members", "threads", "presence", "peers"}
    for kind in rules.QUERY_FRAMES:
        request, answer = rules.CLIENT_FRAMES[kind], rules.CLIENT_FRAMES[f"{kind}_page"]
        assert (request.sender, request.protocol, request.guest) == ("client", 2, False)
        assert (answer.sender, answer.protocol, answer.after_hello) == ("node", 2, False)
    assert rules.CLIENT_FRAMES["peers"].roles == {"agent"}  # not a person, a personal agent
    for kind in ("rooms", "members", "threads", "presence"):
        assert rules.CLIENT_FRAMES[kind].roles >= {"agent", "person", "personal"}


def test_every_link_frame_but_hello_has_a_handler() -> None:
    assert link.LINK_FRAMES["hello"] is None  # only as the first frame, before a link exists
    for frame, handler in link.LINK_FRAMES.items():
        if frame != "hello":
            assert callable(getattr(link.Link, handler)), frame


def test_a_frame_only_a_node_sends_is_refused_from_a_client_and_the_session_goes_on() -> None:
    with running_node() as node:
        from tests.server_support import connect

        with connect(node, "thor-alice") as alice:
            for kind in (
                "welcome",
                "sent",
                "event",
                "caught_up",
                "error",
                "pong",
                "hello",
                "rooms",
            ):
                alice._write({"frame": kind})
                answer = alice._until(lambda f: f.get("frame") == "error")
                assert answer["code"] == "invalid", kind
            assert alice.create_room("still-open")
