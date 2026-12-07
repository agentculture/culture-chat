"""The vectors a page draws: given only for messages the person's own node session returned.

Culture-agents spec 2026-12-02 (security lens): the web program reaches Postgres only as its own
role, which cannot read people or grants, so the node's access check must not be bypassed through
the vectors table. The web program asks the node (as the person) for the room's messages and
gives the vectors of those message ids only: a room without a grant gives none, and a vector
filed under a room for a message the node did not return is not given either. The answer holds
ids and numbers, never a message's text.

Every test runs a real node, the web program connected as a login role of ``<database>_web``,
and asks as a browser would.
"""

from __future__ import annotations

import base64
import json
import struct
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from culture_chat.embed.config import MODEL
from culture_chat.web.vectors import CALLS
from tests.db_roles_support import WEB_ROLE, login_as, vector_text
from tests.page_support import markup, page
from tests.person_support import ANN, add_person, open_person, person_node, room_with
from tests.web_support import Web, call, running_web, sign_in, web_env

PRIVATE_TEXT = "the text of a private plan"
OTHER = "Qwen/Qwen3-Embedding-0.6B"


@contextmanager
def web_as_its_role(pg_admin_dsn: str, pg_dsn: str) -> Iterator[tuple]:
    with (
        person_node(pg_dsn) as node,
        login_as(pg_admin_dsn, pg_dsn, WEB_ROLE) as dsn,
        running_web(node.socket, web_env(node, dsn)) as web,
    ):
        yield node, web


def _store(pg_conn, message_id: str, room: str, seed: float) -> None:
    pg_conn.execute(
        "INSERT INTO vectors (message_id, room, embedding, model) VALUES (%s, %s, %s, %s)",
        (message_id, room, vector_text(seed), MODEL),
    )


def _vectors(web: Web, room: str, cookie: str, since: str | None = None):
    target = f"/api/vectors?room={room}" + (f"&since={since}" if since else "")
    return call(web, "GET", target, ANN, cookie, origin=None)


@pytest.fixture
def scene(pg_admin_dsn: str, pg_dsn: str, pg_conn):
    """Ann holds a grant for ``room`` (joined) and none for ``hidden``; vectors exist for both."""
    with _scene(pg_admin_dsn, pg_dsn, pg_conn) as (_state, found):
        yield found


@pytest.fixture
def placed(pg_admin_dsn: str, pg_dsn: str, pg_conn):
    """The scene, and the node's state directory, where the embed program's file lives."""
    with _scene(pg_admin_dsn, pg_dsn, pg_conn) as found:
        yield found


@contextmanager
def _scene(pg_admin_dsn: str, pg_dsn: str, pg_conn) -> Iterator[tuple]:
    with web_as_its_role(pg_admin_dsn, pg_dsn) as (node, web):
        alice, room = room_with(node)
        hidden = alice.create_room("hidden")
        alice.join(hidden)
        shown = [alice.post(room, f"{PRIVATE_TEXT} {i}") for i in range(3)]
        unseen = alice.post(hidden, PRIVATE_TEXT)
        add_person(pg_conn, ANN, rooms=(room,))
        with open_person(node, ANN) as ann:
            ann.join(room)
        for i, message in enumerate(shown):
            _store(pg_conn, message, room, i / 10)
        _store(pg_conn, unseen, hidden, 0.9)
        _store(pg_conn, unseen + "0", room, 0.8)  # filed under the room, never returned by it
        cookie = sign_in(web, ANN)
        yield node.state, (web, cookie, room, hidden, shown, unseen)


def test_the_vectors_of_a_granted_room_carry_ids_and_numbers_only(scene) -> None:
    web, cookie, room, _hidden, shown, _unseen = scene
    resp = _vectors(web, room, cookie)
    assert resp.status == 200, resp.body
    found = resp.json()
    assert found["ids"] == shown
    assert (found["model"], found["dimension"], found["count"]) == (MODEL, 256, 3)
    assert found["messages"] == 3
    values = struct.unpack(f"<{3 * 256}f", base64.b64decode(found["vectors"]))
    assert values[1] == pytest.approx(0.001, abs=1e-6)
    assert PRIVATE_TEXT.encode() not in resp.body
    assert set(found) == {
        "room",
        "model",
        "dimension",
        "count",
        "messages",
        "not_drawn",
        "ids",
        "vectors",
        "cursor",
        "more",
    }


def test_a_room_without_a_grant_gives_no_vector(scene) -> None:
    web, cookie, _room, hidden, _shown, unseen = scene
    resp = _vectors(web, hidden, cookie)
    assert resp.status in (403, 404)
    assert unseen.encode() not in resp.body
    assert b"vectors" not in resp.body


def test_a_vector_the_node_did_not_return_is_not_given(scene) -> None:
    web, cookie, room, _hidden, _shown, unseen = scene
    found = _vectors(web, room, cookie).json()
    assert unseen + "0" not in found["ids"]
    assert unseen not in found["ids"]


def test_since_gives_the_vectors_written_from_the_cursor_on(scene, pg_conn) -> None:
    web, cookie, room, _hidden, shown, _unseen = scene
    first = _vectors(web, room, cookie).json()
    pg_conn.execute(
        "UPDATE vectors SET created_at = now() + interval '1 second' " "WHERE message_id = %s",
        (shown[2],),
    )
    later = _vectors(web, room, cookie, since=first["cursor"]).json()
    assert shown[2] in later["ids"]
    beyond = _vectors(web, room, cookie, since=later["cursor"]).json()
    assert beyond["ids"] == []  # after the cursor's row: every answer with rows moves it on
    assert beyond["cursor"] == later["cursor"]


@pytest.mark.parametrize(
    "target",
    [
        "/api/vectors",
        "/api/vectors?room=general",
        "/api/vectors?room=thor.x.1&since=soon",
        "/api/vectors?room=thor.x.1&since=9999999999999999999",
        "/api/vectors?room=thor.x.1&since=10000000000000000",
        "/api/vectors?room=thor.x.1&since=5~a%20b",
    ],
)
def test_a_malformed_request_is_refused(scene, target: str) -> None:
    web, cookie, *_ = scene
    assert call(web, "GET", target, ANN, cookie, origin=None).status == 400


def test_the_drawing_page_names_the_script_and_no_text(scene) -> None:
    web, cookie, room, hidden, _shown, _unseen = scene
    resp = page(web, f"/drawing?room={room}", ANN, cookie)
    assert resp.status == 200
    scripts = [s.get("src") or "" for s in markup(resp).all("script")]
    assert any(src.endswith("/vendor/embeddings-tumbler.js") for src in scripts)
    assert any(src.endswith("/js/drawing.js") for src in scripts)
    assert PRIVATE_TEXT.encode() not in resp.body
    assert MODEL.encode() in resp.body
    assert page(web, f"/drawing?room={hidden}", ANN, cookie).status == 404
    room_page = page(web, f"/room?id={room}", ANN, cookie)
    assert f"/drawing?room={room}".encode() in room_page.body


def test_a_person_calling_too_often_is_told_when_to_come_back(scene) -> None:
    web, cookie, room, *_ = scene
    statuses = [_vectors(web, room, cookie).status for _ in range(CALLS)]
    refused = _vectors(web, room, cookie)
    assert statuses == [200] * CALLS
    assert refused.status == 429
    assert refused.json()["error"] == "too_many_requests"
    assert int(refused.header("Retry-After")) >= 1


def test_only_the_configured_models_vectors_are_given_and_named(placed, pg_conn) -> None:
    state, (web, cookie, room, _hidden, shown, _unseen) = placed
    (state / "embed.json").write_text(json.dumps({"gateway": "http://127.0.0.1:9", "model": OTHER}))
    before = _vectors(web, room, cookie).json()
    pg_conn.execute("UPDATE vectors SET model = %s WHERE message_id = %s", (OTHER, shown[1]))
    after = _vectors(web, room, cookie).json()
    drawing = page(web, f"/drawing?room={room}", ANN, cookie)
    assert (before["model"], before["count"]) == (OTHER, 0)  # the old model's are not drawn
    assert (after["model"], after["ids"]) == (OTHER, [shown[1]])
    assert OTHER.encode() in drawing.body
    assert MODEL.encode() not in drawing.body
