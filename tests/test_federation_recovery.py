"""Acceptance: replay from the durable log after a dropped link (c5, c49), and a node restored
from an earlier copy of its store (c48 across a mesh).
"""

from __future__ import annotations

import os
import sqlite3

from tests.federation_support import eventually, everyone, mesh, mesh_room

LINE = [("a", "b"), ("c", "b")]  # c dials b, through a proxy that the test cuts


def _orders(m, room: str) -> list[list[str]]:
    orders = []
    for node in m.nodes.values():
        with node.client() as c:
            orders.append([e["id"] for e in c.history(room)])
    return orders


def test_a_cut_link_with_50_messages_and_a_killed_node_loses_nothing_and_orders_alike() -> None:
    with mesh(("a", "b", "c"), LINE, proxied=(("c", "b"),)) as m:
        room = mesh_room(m["a"], "partition", ["a", "b", "c"])
        everyone(m, room)
        m.proxies[("c", "b")].cut()
        eventually(lambda: not m["c"].linked("b"), what="c sees the link drop")
        with m["a"].client() as alice:
            sent = [alice.post(room, f"during the cut {n}") for n in range(50)]
        eventually(lambda: all(m["b"].holds(i) for i in sent), what="b holds all 50")
        assert not any(m["c"].holds(i) for i in sent)
        m["b"].kill()  # kill -9 of the node that holds them for c
        m["b"].start()
        m.proxies[("c", "b")].restore()
        eventually(lambda: all(m["c"].holds(i) for i in sent), timeout=90, what="c holds all 50")
        texts = m["c"].texts(room)
        assert sorted(texts) == sorted(f"during the cut {n}" for n in range(50))
        assert len(texts) == len(set(texts)) == 50  # each once
        rows = m["c"].rows("SELECT id FROM log WHERE type = 'message.post' AND room = ?", (room,))
        assert sorted(r[0] for r in rows) == sorted(sent)
        eventually(lambda: len({tuple(o) for o in _orders(m, room)}) == 1, what="one order")
        orders = _orders(m, room)
        assert orders[0] == orders[1] == orders[2]
        assert [i for i in orders[0] if i in sent] == sent  # a's own order, kept everywhere


def _restore(state, copy) -> None:
    db = state / "node.db"
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(f"{db}{suffix}")
        except FileNotFoundError:
            pass
    os.replace(copy, db)


def test_a_node_restored_from_an_earlier_copy_sends_and_both_peers_store_and_deliver() -> None:
    with mesh(("a", "b", "c"), [("a", "b"), ("c", "b")]) as m:
        room = mesh_room(m["a"], "restore", ["a", "b", "c"])
        everyone(m, room)
        copy = m["b"].base / "copy.db"
        source = sqlite3.connect(f"file:{m['b'].state / 'node.db'}?mode=ro", uri=True)
        target = sqlite3.connect(copy)
        source.backup(target)
        source.close()
        target.close()
        with m["b"].client() as bob:
            lost = bob.post(room, "after the copy was taken")
        for name in ("a", "c"):
            eventually(lambda n=name: m[n].holds(lost), what=f"{name} holds the later message")
        m["b"].stop()
        _restore(m["b"].state, copy)
        m["b"].start()
        assert not m["b"].holds(lost)  # the restored store lacks it
        m.wait_linked([("a", "b"), ("c", "b")])
        clients = {name: m[name].client() for name in ("a", "c")}
        try:
            for c in clients.values():
                c.subscribe(rooms=[room])
                c.drain()
            with m["b"].client() as bob:
                fresh = bob.post(room, "from the restored node")
            assert fresh.split(".")[1] != lost.split(".")[1]  # a new epoch, so a new id
            for name, c in clients.items():
                got = c.wait_for(lambda f: f["event"]["id"] == fresh, timeout=30)
                assert got["event"]["data"]["text"] == "from the restored node"
                assert m[name].holds(fresh)
        finally:
            for c in clients.values():
                c.close()
        # and its own lost event came back to it from its neighbours, under the old epoch
        eventually(lambda: m["b"].holds(lost), what="b holds its lost message again")
