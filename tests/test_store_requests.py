"""Client request keys are kept with the event, 24 hours, per participant; joined rooms by participant."""

from __future__ import annotations

from pathlib import Path

from culture_chat.store import Store
from tests.store_support import AGENT, EPOCH_A, OTHER, event, message, node_start, room_create

ROOM = f"thor.{EPOCH_A}.2"
DAY_MS = 24 * 3600 * 1000


def test_a_request_key_is_written_with_its_event_and_found_again(tmp_path: Path) -> None:
    with Store(tmp_path / "s.db", "thor") as store:
        store.append(node_start(1))
        store.append(room_create(2))
        store.append(message(3, ROOM), request=("alice", "r1"), now_ms=1_000)
        assert store.request_id("alice", "r1", now_ms=2_000) == f"thor.{EPOCH_A}.3"
        assert store.request_id("bob", "r1", now_ms=2_000) is None
    with Store(tmp_path / "s.db", "thor") as again:
        assert again.request_id("alice", "r1", now_ms=2_000) == f"thor.{EPOCH_A}.3"


def test_a_request_key_expires_after_24_hours(tmp_path: Path) -> None:
    with Store(tmp_path / "s.db", "thor") as store:
        store.append(node_start(1))
        store.append(room_create(2))
        store.append(message(3, ROOM), request=("alice", "r1"), now_ms=1_000)
        assert store.request_id("alice", "r1", now_ms=1_000 + DAY_MS - 1) is not None
        assert store.request_id("alice", "r1", now_ms=1_000 + DAY_MS) is None
        store.append(message(4, ROOM), request=("alice", "r1"), now_ms=1_000 + DAY_MS)
        assert store.request_id("alice", "r1", now_ms=2 + DAY_MS) == f"thor.{EPOCH_A}.4"


def test_rooms_of_a_participant_follow_join_and_leave(tmp_path: Path) -> None:
    with Store(tmp_path / "s.db", "thor") as store:
        store.append(node_start(1))
        store.append(room_create(2))
        store.append(room_create(3, name="other"))
        store.append(event("member.join", 4, {}, room=ROOM))
        store.append(event("member.join", 5, {}, room=f"thor.{EPOCH_A}.3", sender=OTHER))
        assert store.rooms_of(AGENT) == {ROOM}
        store.append(event("member.leave", 6, {"participant": AGENT}, room=ROOM, logical=1))
        assert store.rooms_of(AGENT) == set()
        assert store.rooms_of(OTHER) == {f"thor.{EPOCH_A}.3"}
