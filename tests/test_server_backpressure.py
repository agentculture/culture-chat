"""A client that stops reading is closed at a stated limit, not buffered without end.

Protocol v1, "The client protocol": a session's unsent output is at most
``OUTPUT_LIMIT`` bytes; past it the node closes the session with ``too_large``, and
the client reconnects and subscribes after the last position it processed.
"""

from __future__ import annotations

import time

from culture_chat.client import ChatError, NodeUnavailable
from culture_chat.server.session import OUTPUT_LIMIT
from tests.server_support import connect, running_node

TEXT = "x" * 15000
MOST_POSTS = 3 * OUTPUT_LIMIT // len(TEXT) + 200  # far past the limit plus socket buffers


def _flood_until_closed(node, alice, room: str, who: str) -> None:
    """Post far past the limit, then wait for the node's log of closing ``who``'s session.

    The node logs the close when the connection ends, which is at most the grace
    period after it passed the limit (the client may read the ``too_large`` meanwhile).
    """
    for _ in range(MOST_POSTS):
        alice.post(room, TEXT)
    wanted = f"session of {who} closed by the node: too_large"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if wanted in node.stderr_text():
            return
        time.sleep(0.05)
    raise AssertionError(f"{who} was not closed: {node.stderr_text()[-800:]!r}")


def _first_refusal(client) -> str:
    """Read what the node sent until the connection ends; the error code it ended with."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            client.next_event(timeout=10)
        except ChatError as err:
            return err.code
        except NodeUnavailable:
            return "closed"
    raise AssertionError("the closed session kept sending events")


def test_a_live_subscriber_that_does_not_read_is_closed_and_can_resume() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("flood")
            alice.join(room)
            bob.join(room)
            head = bob.subscribe()
            _flood_until_closed(node, alice, room, "thor-bob")
            assert _first_refusal(bob) in ("too_large", "closed")
            # alice's own session is untouched, and bob resumes from where he was
            last = alice.post(room, "after the flood")
        with connect(node, "thor-bob") as again:
            again.subscribe(rooms=[room], after=head)
            ids = [f["event"]["id"] for f in again.drain()]
            assert last in ids


def test_events_held_back_during_a_stalled_replay_are_bounded_too() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice, connect(node, "thor-bob") as bob:
            room = alice.create_room("backlog")
            alice.join(room)
            bob.join(room)
            for _ in range(OUTPUT_LIMIT // len(TEXT) // 2):  # a log larger than socket buffers
                alice.post(room, TEXT)
            bob._write({"frame": "subscribe", "after": 0})  # and bob never reads the replay
            _flood_until_closed(node, alice, room, "thor-bob")


def test_the_limit_is_stated_in_the_protocol() -> None:
    from pathlib import Path

    text = (Path(__file__).parent.parent / "docs" / "protocol" / "v1.md").read_text()
    assert f"{OUTPUT_LIMIT // (1024 * 1024)} MiB of unsent output" in text

