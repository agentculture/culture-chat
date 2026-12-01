"""The client hands an error the node pushes to the caller instead of dropping it."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from culture_chat.client import ChatError, Client


def _pair() -> tuple[Client, socket.socket]:
    mine, node = socket.socketpair()
    return Client(mine, "thor-alice", "s" * 20, Path("unused"), timeout=5.0), node


def _push(node: socket.socket, *frames: dict) -> None:
    node.sendall(b"".join(json.dumps(f).encode() + b"\n" for f in frames))


def test_next_event_raises_an_error_frame_pushed_by_the_node() -> None:
    client, node = _pair()
    try:
        event = {"frame": "event", "position": 3, "event": {"id": "x"}}
        error = {"frame": "error", "code": "suspended", "detail": "the account is no longer active"}
        _push(node, event, {"frame": "pong", "nonce": "n"}, error)
        assert client.next_event()["position"] == 3
        with pytest.raises(ChatError) as caught:
            client.next_event()
        assert caught.value.code == "suspended"
        assert "no longer active" in caught.value.detail
    finally:
        client.close()
        node.close()


def test_wait_for_raises_it_too() -> None:
    client, node = _pair()
    try:
        _push(node, {"frame": "error", "code": "too_large", "detail": "unread"})
        with pytest.raises(ChatError) as caught:
            client.wait_for(lambda f: True)
        assert caught.value.code == "too_large"
    finally:
        client.close()
        node.close()
