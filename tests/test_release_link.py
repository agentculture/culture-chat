"""A node of the released 0.12.3 linked to a node of this build (design record Decision 1).

Two real node processes over a TLS link on loopback: ``a`` runs this checkout, ``b`` runs
0.12.3 built from its release commit (``tests/release_support.py``). The link protocol stays 1,
so everything 0.12.3 knows keeps working in both directions; a ``run.notice`` the bridge sends
is stored and forwarded by 0.12.3 and shown to none of its clients; and a ``room.scope`` that
adds 0.12.3 to a room's scope leaves it refusing that room, as 0.12.3 always did (it does not
know how to take a room replayed to it), without breaking the link.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from culture_chat.server.accounts import Accounts
from tests.federation_support import eventually, mesh, mesh_room
from tests.release_support import released_wheel

RUN_ID = "a-agent.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"


@pytest.fixture(scope="module")
def released(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("released-0.12.3-link")
    unpacked = base / "unpacked"
    with zipfile.ZipFile(released_wheel(base)) as zipped:
        zipped.extractall(unpacked)
    return unpacked


def _refused(node, event_id: str) -> str | None:
    return next((r["code"] for r in node.refusals() if r.get("id") == event_id), None)


def test_0_12_3_and_this_build_link_and_0_12_3_stores_a_notice_and_shows_it_to_no_one(released):
    with mesh(("a", "b"), [("b", "a")], start=False) as m:
        m["b"].build = released
        accounts = Accounts(m["a"].state / "accounts.json")
        bridge_secret = accounts.add("a-bridge")
        accounts.set_bridge("a-bridge", True)
        for node in m.nodes.values():
            node.start()
        m.wait_linked([("b", "a")])
        starts = m["b"].rows("SELECT raw FROM log WHERE type = 'node.start' AND id LIKE 'b.%'")
        assert '"culture-chat 0.12.3"' in starts[-1][0]  # b really is the released build

        room = mesh_room(m["a"], "shared", ["a", "b"])
        with m["a"].client() as alice:
            alice.join(room)
            root = alice.post(room, "from this build")
        eventually(lambda: m["b"].holds(root), what="0.12.3 holds a's post")
        with m["b"].client() as bob:  # 0.12.3's own client and node
            bob.join(room)
            reply = bob.post(room, "from 0.12.3", thread=root)
        eventually(lambda: m["a"].holds(reply), what="this build holds 0.12.3's reply")

        from culture_chat.client import Client

        with Client.connect("a-bridge", bridge_secret, socket_path=m["a"].socket) as bridge:
            bridge.join(room)
            data = {"text": "Not passed on", "thread": root, "reply_to": reply, "run_id": RUN_ID}
            notice = bridge.send("run.notice", data, room=room)
        eventually(lambda: m["b"].holds(notice), what="0.12.3 stores the notice")
        assert m["b"].event(notice) == m["a"].event(notice)
        assert _refused(m["b"], notice) is None
        with m["b"].client() as bob:
            seen = [e["id"] for e in bob.history(room)]
        assert root in seen
        assert reply in seen
        assert notice not in seen  # stored, and delivered to no client of 0.12.3

        # A room widened to 0.12.3 later: this build replays it, 0.12.3 refuses it as before.
        alone = mesh_room(m["a"], "alone", ["a"])
        with m["a"].client() as alice:
            alice.join(alone)
            early = alice.post(alone, "before b was added")
            widen = alice.send(
                "room.scope", {"scope": {"mode": "listed", "nodes": ["a", "b"]}}, room=alone
            )
        eventually(lambda: _refused(m["b"], widen) is not None, what="0.12.3 judges the scope")
        assert _refused(m["b"], alone) == "out_of_scope"
        assert _refused(m["b"], early) == "unknown_room"
        assert not m["b"].holds(alone)
        assert not m["b"].holds(early)
        with m["a"].client() as alice:  # and the link carries on for the room both hold
            after = alice.post(room, "after the widening")
        eventually(lambda: m["b"].holds(after), what="0.12.3 still receives a's posts")
