"""A node added to a room's scope later is given the room's history (design record Decision 7).

Real node processes on loopback, linked over TLS. The room's owner widens its scope with a
``room.scope``; each neighbour inside the scope that links to the added node replays the room
to it (``resync`` ``scope_added``, then the room's events from its log up to that
``room.scope``). The added node keeps them aside until the ``room.scope`` admits it, then
judges each in display order, so a bridge's ``member.join`` is judged before the
``run.notice`` that depends on it, and the bridge's later ``member.leave`` after it.
"""

from __future__ import annotations

from contextlib import contextmanager

from culture_chat.server.accounts import Accounts
from tests.federation_support import eventually, mesh, mesh_room

RUN_ID = "a-agent.run.01ARZ3NDEKTSV4RRFFQ69G5FAV"


@contextmanager
def bridged_mesh(names, links):
    """A mesh whose node ``a`` also has a bridge identity, ``a-bridge``, and an account with
    the compactor mark, ``a-compact``."""
    with mesh(names, links, start=False) as m:
        accounts = Accounts(m["a"].state / "accounts.json")
        m.bridge_secret = accounts.add("a-bridge")
        accounts.set_bridge("a-bridge", True)
        m.compact_secret = accounts.add("a-compact")
        for node in m.nodes.values():
            node.start()
        m.wait_linked(links)
        yield m


def _bridge(m, who="a-bridge"):
    from culture_chat.client import Client

    secret = m.bridge_secret if who == "a-bridge" else m.compact_secret
    return Client.connect(who, secret, socket_path=m["a"].socket, timeout=15.0)


def _history_with_a_notice(m, room: str) -> dict[str, str]:
    """On a: the owner's root post, the bridge's join, notice and leave, and a post of b's."""
    with m["a"].client() as alice:
        alice.join(room)
        root = alice.post(room, "the run's post")
    with _bridge(m) as bridge:
        joined = bridge.join(room)
        data = {"text": "Not passed on to run", "thread": root, "reply_to": root}
        notice = bridge.send("run.notice", dict(data, run_id=RUN_ID), room=room)
        left = bridge.leave(room)  # after the notice: a judge by final membership would refuse it
    Accounts(m["a"].state / "accounts.json").set_compactor("a-compact", [room])
    with _bridge(m, "a-compact") as compactor:  # the other type that needs membership
        compactor.join(room)
        gist = {"first": root, "last": root, "model": "m", "text": "the gist"}
        compaction = compactor.send("room.compaction", gist, room=room)
        compactor.leave(room)
    eventually(lambda: m["b"].holds(compaction), what="b holds the compaction")
    with m["b"].client() as bob:
        bob.join(room)
        reply = bob.post(room, "from b, before c was added", thread=root)
    ids = {"root": root, "join": joined, "notice": notice, "leave": left, "reply": reply}
    return dict(ids, compaction=compaction)


def _widen(m, room: str, nodes: list[str]) -> str:
    with m["a"].client() as alice:
        return alice.send("room.scope", {"scope": {"mode": "listed", "nodes": nodes}}, room=room)


def _room_ids(node, room: str) -> list[str]:
    rows = node.rows("SELECT id FROM log WHERE id = ? OR room = ? ORDER BY okey", (room, room))
    return [r[0] for r in rows]


def _c_holds_the_room_as_a_does(m, room: str, ids: dict[str, str], scope: str) -> None:
    eventually(lambda: m["c"].holds(scope), what="c holds the room.scope that added it")
    expected = _room_ids(m["a"], room)
    eventually(lambda: _room_ids(m["c"], room) == expected, what="c holds the room's history")
    for what, event_id in ids.items():
        assert m["c"].event(event_id) == m["a"].event(event_id), what  # the original, signed
    assert m["c"].refusals() == []  # a replay to an added node is not a refusal
    with m["c"].client() as carol:
        joined = carol.join(room)
        seen = carol.history(room)
    notice = next(e for e in seen if e["id"] == ids["notice"])
    assert notice["type"] == "run.notice"
    assert "mentions" not in notice["data"]
    assert [e["id"] for e in seen if e["id"] != joined] == expected  # one display order


def test_through_a_relay_a_node_added_later_holds_the_rooms_history_and_its_notice() -> None:
    with bridged_mesh(("a", "b", "c"), [("a", "b"), ("b", "c")]) as m:  # no a-c link
        room = mesh_room(m["a"], "widened", ["a", "b"])
        ids = _history_with_a_notice(m, room)
        eventually(lambda: m["b"].holds(ids["reply"]), what="b holds its own reply")
        assert not m["c"].holds(room)
        scope = _widen(m, room, ["a", "b", "c"])
        _c_holds_the_room_as_a_does(m, room, ids, scope)


def test_between_two_nodes_the_home_node_replays_the_room_to_the_added_one() -> None:
    with bridged_mesh(("a", "c"), [("c", "a")]) as m:
        room = mesh_room(m["a"], "pair", ["a"])
        with m["a"].client() as alice:
            alice.join(room)
            root = alice.post(room, "before c was added")
        with _bridge(m) as bridge:
            joined = bridge.join(room)
            data = {"text": "a notice", "thread": root, "reply_to": root, "run_id": RUN_ID}
            notice = bridge.send("run.notice", data, room=room)
            left = bridge.leave(room)
        scope = _widen(m, room, ["a", "c"])
        ids = {"root": root, "join": joined, "notice": notice, "leave": left}
        _c_holds_the_room_as_a_does(m, room, ids, scope)
        with m["a"].client() as alice:  # and the room lives on: a new post reaches c
            later = alice.post(room, "after c was added")
        eventually(lambda: m["c"].holds(later), what="c holds a later post")


def test_in_a_triangle_both_neighbours_replay_and_c_stores_each_event_once() -> None:
    with bridged_mesh(("a", "b", "c"), [("a", "b"), ("b", "c"), ("a", "c")]) as m:
        room = mesh_room(m["a"], "tri", ["a", "b"])
        ids = _history_with_a_notice(m, room)
        eventually(lambda: m["a"].holds(ids["reply"]), what="a holds b's reply")
        scope = _widen(m, room, ["a", "b", "c"])
        _c_holds_the_room_as_a_does(m, room, ids, scope)
        ids_on_c = _room_ids(m["c"], room)
        assert len(ids_on_c) == len(set(ids_on_c))


def test_a_node_stopped_when_it_was_added_gets_the_history_when_it_starts() -> None:
    with bridged_mesh(("a", "b", "c"), [("a", "b"), ("c", "b")]) as m:
        room = mesh_room(m["a"], "later", ["a", "b"])
        ids = _history_with_a_notice(m, room)
        m["c"].stop()
        scope = _widen(m, room, ["a", "b", "c"])
        eventually(lambda: m["b"].holds(scope), what="b holds the room.scope")
        m["c"].start()
        _c_holds_the_room_as_a_does(m, room, ids, scope)
