"""Acceptance: containment belongs to the room (c2). A room scoped to A and B: B accepts A's
message and C never stores it, in a line A-B-C and in a triangle; and if any node sends it
to C anyway, C refuses it, counts the refusal and writes an audit line.
"""

from __future__ import annotations

import pytest

from culture_chat.federation.certs import trust_entry
from tests.federation_rogue import Rogue, RogueLink
from tests.federation_support import eventually, everyone, mesh, mesh_room
from tests.server_support import short_dir

LAYOUTS = {
    "line": [("a", "b"), ("b", "c")],
    "triangle": [("a", "b"), ("b", "c"), ("a", "c")],
}


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_a_room_scoped_to_a_and_b_never_reaches_c(layout: str) -> None:
    with mesh(("a", "b", "c"), LAYOUTS[layout]) as m:
        scoped = mesh_room(m["a"], "ab", ["a", "b"])
        eventually(lambda: m["b"].holds(scoped), what="b holds the scoped room")
        with m["a"].client() as alice:
            alice.join(scoped)
            secret = alice.post(scoped, "for a and b only")
        eventually(lambda: m["b"].holds(secret), what="b accepts a's message")
        # a sentinel in a room all three hold, sent after: once c has it, c has had every
        # chance to receive the scoped message over every path
        everywhere = mesh_room(m["a"], "abc", ["a", "b", "c"])
        everyone(m, everywhere)
        with m["a"].client() as alice:
            sentinel = alice.post(everywhere, "after the scoped one")
        eventually(lambda: m["c"].holds(sentinel), what="c holds the sentinel")
        assert not m["c"].holds(scoped)
        assert not m["c"].holds(secret)
        assert m["c"].rows("SELECT 1 FROM log WHERE room = ?", (scoped,)) == []
        assert m["c"].refusals() == []  # nobody even offered it


def test_c_refuses_a_scoped_room_and_its_message_when_offered_anyway() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a", "b", "c"), LAYOUTS["line"], extra_trust=[rogue.entry()]) as m:
            scoped = mesh_room(m["a"], "ab", ["a", "b"])
            with m["a"].client() as alice:
                alice.join(scoped)
                secret = alice.post(scoped, "for a and b only")
            eventually(lambda: m["b"].holds(secret), what="b holds the message")
            create, message = m["b"].event(scoped), m["b"].event(secret)
            trusted = [trust_entry(m["c"].state / "node.key", "c")]  # the rogue checks c
            link = RogueLink(rogue, m["c"].port, trusted)
            try:
                refused_create = link.offer(create)
                refused_message = link.offer(message)
            finally:
                link.close()
            assert refused_create["frame"] == "refuse"
            assert refused_create["code"] == "out_of_scope"
            assert refused_message["frame"] == "refuse"
            assert refused_message["code"] in ("unknown_room", "out_of_scope")
            assert not m["c"].holds(scoped)
            assert not m["c"].holds(secret)
            lines = m["c"].refusals()
            assert [(r["id"], r["code"], r["peer"]) for r in lines] == [
                (scoped, "out_of_scope", "m"),
                (secret, refused_message["code"], "m"),
            ]
            counts = eventually(lambda: m["c"].status().get("refused"), what="c's counts")
            assert sum(counts.values()) == 2
