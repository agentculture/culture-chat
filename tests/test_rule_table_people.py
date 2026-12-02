"""Which event types a person or a personal agent may ask for: a list written here (t6).

``tests/test_rule_table.py`` checks that every type has an entry. This checks what the
entries allow a person: if an entry for a type a person may not send (the node's own
``node.start``, the bridge's ``run.notice``, the compactor's ``room.compaction``, or the
``peers`` frame) were made permissive, the table no longer matches the list and the check
lets the person through, and these tests fail.
"""

from __future__ import annotations

import pytest

from culture_chat.server import rules
from culture_chat.server.rules import AGENT, PERSON, PERSONAL, Asker, Refusal, check
from culture_chat.store import Store
from tests.store_support import node_start, room_create

#: What a person and a personal agent may ask for, and nothing else.
PERSON_TYPES = {
    "room.create",
    "room.update",
    "room.scope",
    "member.join",
    "member.leave",
    "message.post",
    "thread.close",
    "presence.update",
}
NOTICE, NODE = "run.notice", "thor"
FORBIDDEN = {"node.start", NOTICE, "room.compaction"}
ANN = {"kind": "person", "email": "ann@example.com"}


def _allowed(table, role: str) -> set[str]:
    return {etype for etype, rule in table.items() if role in rule.roles}


def _everything(_room=None) -> bool:
    return True


def test_a_person_and_a_personal_agent_may_ask_only_for_the_listed_types() -> None:
    assert _allowed(rules.EVENT_RULES, PERSON) == PERSON_TYPES
    assert _allowed(rules.EVENT_RULES, PERSONAL) == PERSON_TYPES
    assert set(rules.EVENT_RULES) == PERSON_TYPES | FORBIDDEN
    assert PERSON not in rules.CLIENT_FRAMES["peers"].roles
    assert PERSONAL not in rules.CLIENT_FRAMES["peers"].roles


def test_the_list_catches_a_forbidden_entry_made_permissive(monkeypatch) -> None:
    widened = rules.EVENT_RULES[NOTICE]._replace(
        roles=frozenset({AGENT, PERSON, PERSONAL}), mark=None
    )
    monkeypatch.setitem(rules.EVENT_RULES, NOTICE, widened)
    assert _allowed(rules.EVENT_RULES, PERSON) != PERSON_TYPES


@pytest.mark.parametrize("role", [PERSON, PERSONAL])
@pytest.mark.parametrize("etype", sorted(FORBIDDEN))
def test_a_person_asking_for_a_forbidden_type_is_refused_by_its_entry(
    tmp_path, role, etype
) -> None:
    """Refused even though every grant and mark test this asker could meet says yes."""
    store = Store(tmp_path / "n.db", NODE)
    try:
        store.append(node_start())
        create = room_create(2, scope={"mode": "listed", "nodes": [NODE]})
        store.append(create)
        asker = Asker(ANN, role, _everything, _everything, _everything, _everything, _everything)
        room = None if not rules.EVENT_RULES[etype].room else create["id"]
        with pytest.raises(Refusal) as caught:
            check(store, NODE, asker, etype, room, {})
        assert caught.value.code == "not_permitted"
        assert "may not send" in caught.value.detail
    finally:
        store.close()
