"""Run output across a link: the origin node is trusted for its own participants.

A receiving node cannot see another node's accounts file, so it stores a run-marked
message its neighbour signed, as it stores any message from a participant of that
node (``docs/links.md``). The check that matters ran at the origin.
"""

from __future__ import annotations

import pytest

from culture_chat.client import ChatError
from culture_chat.server.accounts import Accounts
from tests.federation_support import eventually, everyone, mesh, mesh_room

RUN = {"run_id": "a-worker.run.01ARZ3NDEKTSV4RRFFQ69G5FAV", "kind": "question"}


def test_a_run_message_from_a_bridge_of_another_node_is_stored_and_one_from_a_member_is_not() -> (
    None
):
    with mesh(("a", "b"), [("a", "b")]) as m:
        room = mesh_room(m["a"], "runs", ["a", "b"])
        everyone(m, room)
        with m["a"].client() as agent:
            with pytest.raises(ChatError) as caught:  # a's origin check refuses it
                agent.send("message.post", {"text": "forged", "run": RUN}, room=room)
            assert caught.value.code == "not_permitted"
            Accounts(m["a"].state / "accounts.json").set_bridge("a-agent", True)
            posted = agent.send("message.post", {"text": "genuine", "run": RUN}, room=room)
        eventually(lambda: m["b"].holds(posted), what="b holds the run message")
        assert m["b"].event(posted)["data"]["run"] == RUN
        assert m["b"].refusals() == []
        assert m["b"].texts(room) == ["genuine"]  # the refused one never left a
        assert m["a"].texts(room) == ["genuine"]


def test_b_has_no_say_in_a_flag_it_cannot_see() -> None:
    """b's own flag does not make a's participant a bridge, and a's does not make b's."""
    with mesh(("a", "b"), [("a", "b")]) as m:
        room = mesh_room(m["a"], "runs2", ["a", "b"])
        everyone(m, room)
        Accounts(m["b"].state / "accounts.json").set_bridge("b-agent", True)
        with m["b"].client() as agent:
            posted = agent.send("message.post", {"text": "from b", "run": RUN}, room=room)
        eventually(lambda: m["a"].holds(posted), what="a holds b's run message")
        with m["a"].client() as agent:
            with pytest.raises(ChatError) as caught:
                agent.send("message.post", {"text": "from a", "run": RUN}, room=room)
            assert caught.value.code == "not_permitted"
