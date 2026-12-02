"""A ``scope_added`` pass on a link is bounded (design record Decision 7, ``federation/link.py``).

A ``resync`` ``scope_added`` opens a pass for one room, the one whose ``room.create`` is the next
event on the connection; the pass ends when that room is admitted. Outside an open pass a
replayed event is refused as before. A reader driven frame by frame, with no socket: the
writer records the frames the link answers with.
"""

from __future__ import annotations

import asyncio
import json
import types

import pytest

from culture_chat.federation import replay
from culture_chat.federation.link import Link
from culture_chat.federation.mesh import Mesh
from culture_chat.store import Cursor
from culture_chat.store.linkstate import MAX_REWIND_ORIGINS
from tests.scope_support import agent, listed, new_world

OWNER = agent("odin-owner")


class Writer:
    """What a link writes to: the frames it sent, decoded."""

    def __init__(self) -> None:
        self.frames: list[dict] = []
        self.transport = types.SimpleNamespace(get_write_buffer_size=lambda: 0)

    def is_closing(self) -> bool:
        return False

    def write(self, data: bytes) -> None:
        self.frames.append(json.loads(data))


class FakeMesh:
    """The part of the mesh a link's reader uses."""

    def __init__(self, w: dict):
        self.node, self.trust, self.refused = w["node"], w["trust"], []
        self.audit = types.SimpleNamespace(skewed=0)

    def refuse(self, peer: str, code: str, event, detail: str) -> None:
        self.refused.append((event.get("id"), code))

    def note_unknown_origin(self, *_: object) -> None:
        """No unknown origin is offered here."""

    async def admit(self, room: str) -> list[str]:
        return await replay.admit(self.node, room, self.trust, self.refuse)


@pytest.fixture
def link(tmp_path):
    w = new_world(tmp_path)
    mesh = FakeMesh(w)
    found = Link(mesh, "loki", None, Writer(), "loki", "E", None)
    found.w, found.position = w, 0
    yield found
    w["node"].store.close()


def _offer(link: Link, event: dict) -> str:
    """Offer one event frame; ``kept``, ``stored`` or the refusal code."""
    link.position += 1
    link._on_event({"frame": "event", "position": link.position, "event": event})
    answer = link.writer.frames[-2] if len(link.writer.frames) > 1 else None
    if answer is not None and answer["frame"] == "refuse" and answer["position"] == link.position:
        return answer["code"]
    if link.w["store"].get(event["id"]) is not None:
        return "stored"
    return "kept" if link.w["store"].held_event(event["id"]) else "dropped"


def _room(link: Link, name: str, at: int) -> tuple[dict, dict]:
    """A room of odin's that leaves thor out, and one message of it."""
    odin = link.w["odin"]
    create = odin.event(
        "room.create", OWNER, {"name": name, "scope": listed("odin", "loki")}, at=at
    )
    post = odin.event("message.post", OWNER, {"text": name}, create["id"], at=at + 1)
    return create, post


def test_without_a_resync_a_room_left_out_is_refused_as_before(link):
    create, post = _room(link, "a", 0)
    assert _offer(link, create) == "out_of_scope"
    assert _offer(link, post) == "unknown_room"
    assert link.w["store"].held_count() == 0


def test_a_resync_opens_a_pass_for_the_next_creation_only(link):
    a_create, a_post = _room(link, "a", 0)
    b_create, b_post = _room(link, "b", 10)
    link._on_resync({"frame": "resync", "reason": "scope_added"})
    assert _offer(link, a_create) == "kept"
    assert link.opened == {a_create["id"]}
    assert _offer(link, a_post) == "kept"
    assert _offer(link, b_create) == "out_of_scope"  # no resync before it: no pass for b
    assert _offer(link, b_post) == "unknown_room"
    link._on_resync({"frame": "resync", "reason": "scope_added"})
    assert _offer(link, b_post) == "unknown_room"  # the event after it is no creation
    assert link.opened == {a_create["id"]}


def test_a_pass_ends_when_its_room_is_admitted(link):
    create, post = _room(link, "a", 0)
    room = create["id"]
    link._on_resync({"frame": "resync", "reason": "scope_added"})
    assert [_offer(link, e) for e in (create, post)] == ["kept", "kept"]
    widen = link.w["odin"].event(
        "room.scope", OWNER, {"scope": listed("odin", "loki", "thor")}, room, at=5
    )
    assert _offer(link, widen) == "kept"
    assert link.to_admit == room  # the reader admits before it reads the next frame
    asyncio.run(link._admit(link.to_admit))
    assert link.opened == set()
    assert [link.w["store"].get(e["id"]) is not None for e in (create, post, widen)] == [True] * 3
    assert link.w["store"].held_count() == 0


def test_a_pass_never_admitted_keeps_its_events_only_until_their_age(link):
    store, w = link.w["store"], link.w
    create, post = _room(link, "a", 0)
    link._on_resync({"frame": "resync", "reason": "scope_added"})
    assert [_offer(link, e) for e in (create, post)] == ["kept", "kept"]
    assert store.expire_held(replay.KEEP_FOR_MS) == 0
    clock = [store._now() + replay.KEEP_FOR_MS + 1]
    store._now = lambda: clock[0]
    assert store.expire_held(replay.KEEP_FOR_MS) == 2
    assert store.held_count() == 0
    assert w["store"].get(create["id"]) is None


def test_rewind_points_are_capped_per_neighbour(link):
    store = link.w["store"]
    point = Cursor("loki", 1, "loki.X.1")
    for i in range(MAX_REWIND_ORIGINS):
        assert store.note_rewind("loki", f"o{i}", point)
    assert not store.note_rewind("loki", "past", point)
    assert store.note_rewind("odin", "past", point)  # another neighbour has its own
    assert len(store.rewinds()["loki"]) == MAX_REWIND_ORIGINS


def _mesh(w, folder):
    (folder / "trust.json").write_text("[]")
    return Mesh(w["node"], folder, folder / "thor.key", None)


def test_the_mesh_remembers_at_most_the_capped_rewind_points(link, tmp_path):
    mesh = _mesh(link.w, tmp_path)
    for i in range(MAX_REWIND_ORIGINS + 10):
        mesh.note_unknown_origin("loki", f"o{i}", None)
    assert len(mesh._noted["loki"]) == MAX_REWIND_ORIGINS
    assert len(link.w["store"].rewinds()["loki"]) == MAX_REWIND_ORIGINS


def test_kept_events_past_their_age_are_dropped_when_the_node_starts(link, tmp_path):
    store = link.w["store"]
    create, post = _room(link, "a", 0)
    link._on_resync({"frame": "resync", "reason": "scope_added"})
    assert [_offer(link, e) for e in (create, post)] == ["kept", "kept"]
    clock = [store._now() + replay.KEEP_FOR_MS + 1]
    store._now = lambda: clock[0]
    mesh = _mesh(link.w, tmp_path)

    async def start_and_stop() -> None:
        await mesh.start()
        await mesh.stop()

    asyncio.run(start_and_stop())
    assert store.held_count() == 0
