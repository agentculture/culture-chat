"""``peers``: each link with its state and no key material (t7, c23, h21).

Real nodes linked over TLS on loopback (``tests/federation_support.py``); the answer is read
over client protocol 2 as an agent of the node.
"""

from __future__ import annotations

import json

from tests.federation_support import eventually, mesh
from tests.query_support import AgentV2, items


def _ask(node) -> list[dict]:
    with AgentV2.connect(node.agent, node.secret, socket_path=node.socket, timeout=15.0) as me:
        return items(me, "peers")


def test_peers_returns_each_link_with_its_state_and_no_key_material() -> None:
    with mesh(("a", "b", "c"), [("a", "b"), ("c", "a")]) as m:
        found = _ask(m["a"])
        assert found == [
            {"name": "b", "state": "up", "caught_up": True},
            {"name": "c", "state": "up", "caught_up": True},
        ]
        assert all(set(peer) == {"name", "state", "caught_up"} for peer in found)
        # nothing of a key, a certificate or an address is in the answer
        with AgentV2.connect(m["a"].agent, m["a"].secret, socket_path=m["a"].socket) as me:
            me._write({"frame": "peers"})
            raw = json.dumps(me._until(lambda f: f.get("frame") == "peers_page"))
        trust = json.loads((m["a"].state / "trust.json").read_text())
        public = (m["a"].state / "link.crt").read_text()
        for secret in [json.dumps(t[k]) for t in trust for k in t if k != "node"] + [
            public,
            "127.0.0.1",
            str(m["b"].port),
            m["a"].ready["public_key"],
        ]:
            assert secret.strip('"') not in raw
        # the accepting side lists the neighbour that dialled it
        assert _ask(m["b"]) == [{"name": "a", "state": "up", "caught_up": True}]


def test_a_neighbour_the_node_dials_that_is_not_there_is_down() -> None:
    with mesh(("a", "b"), [("a", "b")], start=False) as m:
        m["a"].start()
        found = eventually(lambda: _ask(m["a"]), what="a lists the neighbour it dials")
        assert found == [{"name": "b", "state": "down", "caught_up": False}]
        m["b"].start()
        m.wait_linked([("a", "b")])
        assert _ask(m["a"]) == [{"name": "b", "state": "up", "caught_up": True}]
        m["b"].stop()
        eventually(lambda: _ask(m["a"])[0]["state"] == "down", what="the link is seen down")


def test_peers_pages_by_name_and_a_node_with_no_links_has_none() -> None:
    with mesh(("a", "b", "c"), [("a", "b"), ("a", "c")]) as m:
        with AgentV2.connect(m["a"].agent, m["a"].secret, socket_path=m["a"].socket) as me:
            from tests.query_support import pages

            got = pages(me, "peers", limit=1)
            assert [p["peers"][0]["name"] for p in got] == ["b", "c"]
            assert "next" in got[0]
            assert "next" not in got[1]
    with mesh(("solo",), []) as m:
        assert _ask(m["solo"]) == []
