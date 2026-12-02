"""The web program passes the grant's level through: ``writable`` in ``GET /api/rooms`` and a
clear JSON refusal for a post into a room the person may only read."""

from __future__ import annotations

from culture_chat.server.rules import READ_ONLY
from culture_chat.web.routes.messages import NODE_TEXTS
from tests.person_support import ANN, add_person, grant, open_person, room_with
from tests.web_support import call, sign_in, web_on_node


def test_a_read_only_room_says_so_in_the_list_and_refuses_a_post_with_the_reason(
    pg_conn, pg_dsn
) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, reading = room_with(node, "reading")
        writing = alice.create_room("writing")
        add_person(pg_conn, ANN)
        grant(pg_conn, ANN, reading, "read")
        grant(pg_conn, ANN, writing, "write")
        with open_person(node, ANN) as ann:
            ann.join(reading)
        cookie = sign_in(web, ANN)
        listed = call(web, "GET", "/api/rooms", ANN, cookie)
        assert {r["id"]: r["writable"] for r in listed.json()["rooms"]} == {
            reading: False,
            writing: True,
        }
        refused = call(web, "POST", "/api/messages", ANN, cookie, {"room": reading, "text": "x"})
        assert refused.status == 403
        assert refused.json()["error"] == "not_permitted"
        assert "read-only" in refused.json()["detail"]
        # a fixed text of the web program's, never the node's own detail
        assert refused.json()["detail"] == NODE_TEXTS["not_permitted"]
        assert refused.json()["detail"] != READ_ONLY
