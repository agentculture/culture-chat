"""Acceptance: an event claiming origin A that A did not send is refused by B and by C, and
each refusal is counted and audited (c4). The forger is a node both trust, which holds
its own key but not A's.
"""

from __future__ import annotations

from culture_chat.federation.certs import trust_entry
from tests.federation_rogue import Rogue, RogueLink
from tests.federation_support import eventually, everyone, mesh, mesh_room
from tests.server_support import short_dir

LINE = [("a", "b"), ("b", "c")]


def _offer_to(node, rogue: Rogue, events: list[dict]) -> list[dict]:
    link = RogueLink(rogue, node.port, [trust_entry(node.state / "node.key", node.name)])
    try:
        return [link.offer(e) for e in events]
    finally:
        link.close()


def test_an_event_claiming_origin_a_that_a_did_not_send_is_refused_by_b_and_c() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a", "b", "c"), LINE, extra_trust=[rogue.entry()]) as m:
            room = mesh_room(m["a"], "open", ["a", "b", "c"])
            everyone(m, room)
            alice = {"kind": "agent", "id": "a-agent"}
            # 1. id and sender say a, signed by m: the signature is not a's
            forged = rogue.event("message.post", alice, {"text": "I am a"}, origin="a", room=room)
            # 2. id says m and m signs it, but the sender is a's agent
            borrowed = rogue.event("message.post", alice, {"text": "for a"}, room=room)
            # 3. an origin nobody trusts
            stranger = rogue.event(
                "message.post",
                {"kind": "agent", "id": "z-x"},
                {"text": "hi"},
                origin="z",
                room=room,
            )
            expected = ["bad_signature", "sender_not_of_origin", "unknown_origin"]
            for name in ("b", "c"):
                answers = _offer_to(m[name], rogue, [forged, borrowed, stranger])
                assert [a["frame"] for a in answers] == ["refuse"] * 3
                assert [a["code"] for a in answers] == expected
                for event in (forged, borrowed, stranger):
                    assert not m[name].holds(event["id"])
                audit = m[name].refusals()
                assert [(r["id"], r["code"], r["peer"]) for r in audit] == [
                    (forged["id"], "bad_signature", "m"),
                    (borrowed["id"], "sender_not_of_origin", "m"),
                    (stranger["id"], "unknown_origin", "m"),
                ]
                assert all(r["origin"] == r["id"].split(".")[0] for r in audit)
                counts = eventually(
                    lambda n=name: m[n].status().get("refused", {}).get("unknown_origin"),
                    what=f"{name}'s counts",
                )
                assert counts == 1
                assert m[name].status()["refused"] == {
                    "bad_signature": 1,
                    "sender_not_of_origin": 1,
                    "unknown_origin": 1,
                }
            # nothing forged reached a either (b refused it, so b forwarded nothing)
            assert not any(m["a"].holds(e["id"]) for e in (forged, borrowed, stranger))


def test_a_changed_event_breaks_the_signature_and_is_refused() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a", "b"), [("a", "b")], extra_trust=[rogue.entry()]) as m:
            room = mesh_room(m["a"], "open", ["a", "b"])
            everyone(m, room)
            with m["a"].client() as alice:
                posted = alice.post(room, "original")
            eventually(lambda: m["b"].holds(posted))
            changed = dict(m["a"].event(posted))
            changed["data"] = {"text": "changed by a relay"}
            changed["id"] = changed["id"].rsplit(".", 1)[0] + ".999"
            [answer] = _offer_to(m["b"], rogue, [changed])
            assert answer["code"] == "bad_signature"
            assert m["b"].texts(room) == ["original"]
