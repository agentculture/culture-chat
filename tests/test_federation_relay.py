"""Acceptance: events cross more than one hop, a duplicate is stored and delivered once,
and the trace context that leaves the origin is the one that arrives (c3, c5, c54).

Real node processes on loopback, linked over TLS 1.3 by the link protocol.
"""

from __future__ import annotations

import time

from tests.federation_support import eventually, everyone, mesh, mesh_room

LINE = [("a", "b"), ("b", "c")]  # no a-c link
TRIANGLE = [("a", "b"), ("b", "c"), ("a", "c")]
TRACE = {
    "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
    "tracestate": "culture=thor",
}


def test_in_a_line_a_message_from_a_is_stored_on_c_once_with_the_same_id() -> None:
    with mesh(("a", "b", "c"), LINE) as m:
        room = mesh_room(m["a"], "line", ["a", "b", "c"])
        everyone(m, room)
        with m["a"].client() as alice:
            posted = alice.post(room, "over two hops")
        eventually(lambda: m["c"].holds(posted), what="c holds the message")
        rows = m["c"].rows("SELECT id FROM log WHERE type = 'message.post'")
        assert rows == [(posted,)]
        assert m["c"].event(posted) == m["a"].event(posted)  # signature and all, unchanged


def test_in_a_triangle_an_event_from_two_neighbours_is_stored_and_delivered_once() -> None:
    with mesh(("a", "b", "c"), TRIANGLE) as m:
        room = mesh_room(m["a"], "tri", ["a", "b", "c"])
        everyone(m, room)
        with m["c"].client() as carol:
            carol.subscribe(rooms=[room])
            carol.drain()
            with m["a"].client() as alice:
                posted = alice.post(room, "two paths to c")
            got = carol.wait_for(lambda f: f["event"]["id"] == posted, timeout=30)
            assert got["event"]["data"]["text"] == "two paths to c"
            # both neighbours of c hold it, so both offer it to c; give the second copy time
            eventually(lambda: m["b"].holds(posted), what="b holds the message")
            time.sleep(1.0)
            again = [f for f in carol.drain() if f["event"]["id"] == posted]
            assert again == []  # delivered once
        rows = m["c"].rows("SELECT id FROM log WHERE id = ?", (posted,))
        assert len(rows) == 1
        assert m["c"].refusals() == []  # a duplicate is not a refusal


def test_the_trace_context_that_leaves_a_is_the_one_that_arrives_at_c() -> None:
    with mesh(("a", "b", "c"), LINE) as m:
        room = mesh_room(m["a"], "traced", ["a", "b", "c"])
        everyone(m, room)
        with m["a"].client() as alice:
            posted = alice.post(room, "traced message", trace=TRACE)
        eventually(lambda: m["c"].holds(posted), what="c holds the traced message")
        assert m["a"].event(posted)["trace"] == TRACE
        assert m["c"].event(posted)["trace"] == TRACE
        with m["c"].client() as carol:
            seen = next(e for e in carol.history(room) if e["id"] == posted)
        assert seen["trace"] == TRACE


def test_a_message_from_c_reaches_a_and_all_three_list_the_room_in_one_order() -> None:
    with mesh(("a", "b", "c"), LINE) as m:
        room = mesh_room(m["a"], "order", ["a", "b", "c"])
        everyone(m, room)
        sent = []
        for name in ("a", "c", "b", "c", "a"):
            with m[name].client() as c:
                sent.append(c.post(room, f"from {name}"))
        for node in m.nodes.values():
            for event_id in sent:
                eventually(lambda: node.holds(event_id), what=f"{node.name} holds {event_id}")
        orders = []
        for node in m.nodes.values():
            with node.client() as c:
                orders.append([e["id"] for e in c.history(room)])
        assert orders[0] == orders[1] == orders[2]
