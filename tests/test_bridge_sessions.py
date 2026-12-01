"""``bridge run``'s sessions, driven in process: which sign-in waits; a stop while signing in."""

from __future__ import annotations

import argparse
from contextlib import contextmanager

import pytest

from culture_chat.cli._commands import bridge as bridge_cmd


class _Store:
    """A bridge store whose chat position moves on every read (progress, never stuck)."""

    def __init__(self) -> None:
        self.reads = 0

    def chat_position(self) -> int:
        self.reads += 1
        return self.reads


class _Bridge:
    made: list = []

    def __init__(self, chat, core, store, log=None) -> None:
        _Bridge.made.append(chat)
        self.me, self.node = {"id": "thor-bridge"}, "thor"

    def start(self) -> None:
        pass


@pytest.fixture
def pieces(monkeypatch):
    """The bridge command with its node, core and session loop replaced; records the waits."""
    seen = {"waits": [], "cores": 0, "announced": 0, "on_sign_in": None}

    @contextmanager
    def signed_in(args, *, wait=0.0, log=None, stopped=None):
        seen["waits"].append(wait)
        if seen["on_sign_in"]:
            seen["on_sign_in"]()
        yield object()

    def core(args):
        seen["cores"] += 1
        return object()

    def announce(args, bridge):
        seen["announced"] += 1

    _Bridge.made = []
    monkeypatch.setattr(bridge_cmd, "signed_in", signed_in)
    monkeypatch.setattr(bridge_cmd, "_core", core)
    monkeypatch.setattr(bridge_cmd, "_announce", announce)
    monkeypatch.setattr("culture_chat.bridge.service.Bridge", _Bridge)
    return seen


def _args() -> argparse.Namespace:
    return argparse.Namespace(node_wait=30.0, poll=0.1, json=True)


def test_only_the_first_sign_in_waits_for_the_node_a_reconnect_does_not(pieces, monkeypatch):
    answers = iter([True, True, False])  # too_large twice, then stopped
    monkeypatch.setattr(bridge_cmd, "serve_session", lambda bridge, poll, stop: next(answers))
    bridge_cmd._serve_until_stopped(_args(), _Store(), {"now": False})
    assert pieces["waits"] == [30.0, 0.0, 0.0]
    assert pieces["announced"] == 1


def test_a_stop_that_lands_while_the_node_answers_the_hello_contacts_no_core(pieces, monkeypatch):
    stop = {"now": False}
    pieces["on_sign_in"] = lambda: stop.update(now=True)  # the signal lands during sign-in
    served = []
    monkeypatch.setattr(bridge_cmd, "serve_session", lambda *a: served.append(a) or False)
    bridge_cmd._serve_until_stopped(_args(), _Store(), stop)
    assert pieces["cores"] == 0
    assert _Bridge.made == []
    assert pieces["announced"] == 0
    assert served == []


def test_a_stop_during_the_wait_ends_the_bridge_quietly(pieces, monkeypatch):
    from culture_chat.client import WaitStopped

    stop, asked = {"now": False}, []

    @contextmanager
    def signed_in(args, *, wait=0.0, log=None, stopped=None):
        stop["now"] = True  # the signal lands while the client waits
        asked.append(stopped())  # the wait asks the bridge's own stop flag
        raise WaitStopped("stopped while waiting for the node")
        yield  # pragma: no cover

    monkeypatch.setattr(bridge_cmd, "signed_in", signed_in)
    bridge_cmd._serve_until_stopped(_args(), _Store(), stop)  # returns: no error, exit 0
    assert asked == [True]
    assert pieces["cores"] == 0
