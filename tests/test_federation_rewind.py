"""Rewind points on disk (design record Decision 8): events refused for an unknown origin come
back after ``links admit``, across a restart of the node as well.

A node that refuses an event because its origin is not in its trust list writes, per neighbour
and origin, where that neighbour's log stood before the first such event. When the trust list
gains the origin, the node moves its cursor for the neighbour back to that point, on disk, and
the next link replays from there. The real-process tests edit the trust file as ``links admit``
would; the store tests read the table directly.
"""

from __future__ import annotations

import json

from culture_chat.federation.certs import trust_entry
from culture_chat.store import Cursor, Store
from tests.federation_rogue import Rogue, RogueLink
from tests.federation_support import eventually, mesh, write_json
from tests.server_support import short_dir


def _trust(node) -> list[dict]:
    return json.loads((node.state / "trust.json").read_text())


def _refused_as_unknown(node, event_id: str) -> bool:
    return any(
        r.get("id") == event_id and r.get("code") == "unknown_origin" for r in node.refusals()
    )


def _refused_start(m, rogue) -> str:
    """The rogue ``m`` gives b an event of its own; a, which does not trust m, refuses it."""
    start = rogue.event("node.start", {"kind": "node", "node": "m"}, {"software": "r 0"})
    link = RogueLink(rogue, m["b"].port, [trust_entry(m["b"].state / "node.key", "b")])
    try:
        assert link.offer(start)["frame"] == "ack"
    finally:
        link.close()
    eventually(lambda: _refused_as_unknown(m["a"], start["id"]), what="a refuses m's event")
    assert not m["a"].holds(start["id"])
    return start["id"]


def _mesh_where_a_does_not_trust_m(rogue):
    """a dials b; b trusts the rogue m, a does not (its trust list is written before it starts)."""
    the_mesh = mesh(("a", "b"), [("a", "b")], extra_trust=[rogue.entry()], start=False)
    m = the_mesh.__enter__()
    entry = next(t for t in _trust(m["a"]) if t["node"] == "m")
    write_json(m["a"].state / "trust.json", [t for t in _trust(m["a"]) if t["node"] != "m"])
    for node in m.nodes.values():
        node.start()
    m.wait_linked([("a", "b")])
    return the_mesh, m, entry


def test_an_origin_admitted_after_a_restart_brings_back_its_events_refused_before() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        the_mesh, m, entry = _mesh_where_a_does_not_trust_m(rogue)
        try:
            refused = _refused_start(m, rogue)
            m["a"].stop()  # whatever a remembered in memory is gone
            m["a"].start()
            m.wait_linked([("a", "b")])
            write_json(m["a"].state / "trust.json", _trust(m["a"]) + [entry])  # links admit m
            eventually(lambda: m["a"].holds(refused), what="a holds m's earlier event")
        finally:
            the_mesh.__exit__(None, None, None)


def test_an_origin_admitted_while_the_node_is_stopped_is_replayed_at_its_start() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        the_mesh, m, entry = _mesh_where_a_does_not_trust_m(rogue)
        try:
            refused = _refused_start(m, rogue)
            m["a"].stop()
            write_json(m["a"].state / "trust.json", _trust(m["a"]) + [entry])  # admitted offline
            m["a"].start()
            eventually(lambda: m["a"].holds(refused), what="a holds m's earlier event")
            assert m["a"].rows("SELECT COUNT(*) FROM link_rewind") == [(0,)]  # used, then gone
        finally:
            the_mesh.__exit__(None, None, None)


# -- the store's side, read directly --------------------------------------------------------


def test_a_rewind_point_is_kept_on_disk_and_only_the_first_per_origin(tmp_path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        store.note_rewind("odin", "loki", Cursor("odin", 5, "odin.E.5"))
        store.note_rewind("odin", "loki", Cursor("odin", 9, "odin.E.9"))  # a later one: kept out
        store.note_rewind("odin", "vali", None)  # before anything of odin's: from the start
    with Store(tmp_path / "n.db", "thor") as store:
        assert store.rewinds() == {
            "odin": {"loki": Cursor("odin", 5, "odin.E.5"), "vali": None},
        }


def test_gaining_an_origin_moves_the_cursor_back_on_disk_and_never_forward(tmp_path) -> None:
    with Store(tmp_path / "n.db", "thor") as store:
        store.set_cursor(Cursor("odin", 40, "odin.E.40"))
        store.set_cursor(Cursor("frey", 3, "frey.E.3"))
        store.note_rewind("odin", "loki", Cursor("odin", 5, "odin.E.5"))
        store.note_rewind("frey", "loki", Cursor("frey", 7, "frey.E.7"))  # after its cursor
        store.note_rewind("odin", "vali", None)
        assert store.take_rewinds({"loki"}) == {"odin", "frey"}
        assert store.cursor("odin") == Cursor("odin", 5, "odin.E.5")
        assert store.cursor("frey") == Cursor("frey", 3, "frey.E.3")  # never moved forward
        assert store.rewinds() == {"odin": {"vali": None}}
        assert store.take_rewinds({"vali"}) == {"odin"}
        assert store.cursor("odin") is None  # from the beginning of odin's log
        assert store.rewinds() == {}
        assert store.take_rewinds({"loki", "vali"}) == set()
