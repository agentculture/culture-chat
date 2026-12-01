"""Acceptance: events cross more than one hop, a duplicate is stored and delivered once,
and the trace context that leaves the origin is the one that arrives (c3, c5, c54).

Real node processes on loopback, linked over TLS 1.3 by the link protocol.
"""

from __future__ import annotations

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


def _position(node, event_id: str) -> int:
    return node.rows("SELECT position FROM log WHERE id = ?", (event_id,))[0][0]


def _cursor(node, neighbour: str) -> int:
    rows = node.rows("SELECT position FROM cursors WHERE neighbour = ?", (neighbour,))
    return rows[0][0] if rows else 0


def _ids_until(client, last: str) -> list[str]:
    """The ids of every event delivered to ``client`` up to and including ``last``."""
    ids: list[str] = []
    while last not in ids:
        ids.append(client.next_event(timeout=30)["event"]["id"])
    return ids


def test_in_a_triangle_an_event_from_two_neighbours_is_stored_and_delivered_once() -> None:
    with mesh(("a", "b", "c"), TRIANGLE) as m:
        room = mesh_room(m["a"], "tri", ["a", "b", "c"])
        everyone(m, room)
        with m["c"].client() as carol:
            carol.subscribe(rooms=[room])
            carol.drain()
            with m["a"].client() as alice:
                posted = alice.post(room, "two paths to c")
                marker = alice.post(room, "after it, on both paths")
            # b stores posted before marker and sends its log in order, so once c's cursor
            # for b has passed marker, c has processed both neighbours' copies of posted
            eventually(lambda: m["b"].holds(marker), what="b holds the marker")
            at_b = _position(m["b"], marker)
            eventually(lambda: _cursor(m["c"], "b") >= at_b, what="c past b's marker")
            eventually(lambda: _cursor(m["c"], "a") >= _position(m["a"], marker), what="c past a")
            with m["c"].client() as cleo:  # delivered to carol after anything c did before it
                last = cleo.post(room, "a last word from c")
            seen = _ids_until(carol, last)
        assert seen.count(posted) == 1  # delivered once
        assert seen.count(marker) == 1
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
