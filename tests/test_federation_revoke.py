"""Changes to the trust list while links are up: a revoked neighbour is cut at once, an
invalid list cuts every link, and an admitted origin's earlier refused events come back.

Real node processes on loopback; the trust file is edited as ``links revoke`` and
``links admit`` would edit it.
"""

from __future__ import annotations

import json
import time

from culture_chat.federation.certs import trust_entry
from culture_chat.federation.mesh import TRUST_CHECK_EVERY
from tests.federation_rogue import Rogue, RogueLink
from tests.federation_support import eventually, everyone, mesh, mesh_room, write_json
from tests.server_support import short_dir

#: How long a node may take to cut a link after its trust list changed: one check
#: interval, plus the time for the ``bye`` to cross loopback and the status to be written.
CUT_WITHIN = TRUST_CHECK_EVERY + 2.0


def _trust(node) -> list[dict]:
    return json.loads((node.state / "trust.json").read_text())


def _without(node, name: str) -> None:
    write_json(node.state / "trust.json", [t for t in _trust(node) if t["node"] != name])


def _unlinked(node, peer: str) -> bool:
    return peer not in node.status().get("links", {})


def test_a_revoked_neighbour_is_cut_within_the_stated_time_and_gets_no_new_event() -> None:
    with mesh(("a", "b"), [("b", "a")]) as m:
        room = mesh_room(m["a"], "ab", ["a", "b"])
        everyone(m, room)
        _without(m["a"], "b")
        eventually(lambda: _unlinked(m["b"], "a"), timeout=CUT_WITHIN, what="b's link cut")
        assert _unlinked(m["a"], "b")
        with m["a"].client() as alice:
            secret = alice.post(room, "after the revoke")
        time.sleep(CUT_WITHIN)  # b keeps dialling; a refuses it at the TLS handshake
        assert not m["b"].holds(secret)
        assert _unlinked(m["a"], "b")


def test_an_invalid_trust_list_closes_every_link() -> None:
    with mesh(("a", "b", "c"), [("b", "a"), ("c", "a")]) as m:
        (m["a"].state / "trust.json").write_text('[{"node": "b", "cert": "not base64"}]')
        eventually(lambda: _unlinked(m["b"], "a"), timeout=CUT_WITHIN, what="b's link cut")
        eventually(lambda: _unlinked(m["c"], "a"), timeout=CUT_WITHIN, what="c's link cut")


def _refused_as_unknown(node, event_id: str) -> bool:
    return any(
        r.get("id") == event_id and r.get("code") == "unknown_origin" for r in node.refusals()
    )


def test_admitting_an_origin_brings_back_its_events_refused_before() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a", "b"), [("a", "b")], extra_trust=[rogue.entry()]) as m:
            entry = next(t for t in _trust(m["a"]) if t["node"] == "m")
            _without(m["a"], "m")
            time.sleep(CUT_WITHIN)  # a has read its list without m
            start = rogue.event("node.start", {"kind": "node", "node": "m"}, {"software": "r 0"})
            link = RogueLink(rogue, m["b"].port, [trust_entry(m["b"].state / "node.key", "b")])
            try:
                assert link.offer(start)["frame"] == "ack"
            finally:
                link.close()
            eventually(lambda: _refused_as_unknown(m["a"], start["id"]), what="a refuses m")
            assert not m["a"].holds(start["id"])
            write_json(m["a"].state / "trust.json", _trust(m["a"]) + [entry])
            eventually(lambda: m["a"].holds(start["id"]), what="a holds m's earlier event")
            m.wait_linked([("a", "b")])
