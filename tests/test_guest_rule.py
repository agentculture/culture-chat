"""The guest rule: a guest's session reaches only sandbox rooms and only allowed frames (t6).

Rule 1 of the four access rules. Guests are off in this delivery (design record
Decision 4, the owner's answer 9): no configuration turns them on, so these tests build a
node in this process with a guest policy (``tests/inprocess_support.py``). A grant does not
widen what a guest reaches.
"""

from __future__ import annotations

import dataclasses

import pytest

from culture_chat.client import ChatError, Client
from culture_chat.person_client import PersonClient
from culture_chat.server import rules
from culture_chat.server.access import Guests
from culture_chat.server.main import Config, Server
from tests.inprocess_support import in_process_node
from tests.person_support import received_before_barrier

GUS = "gus@example.com"


def _code(fn, *args, **kw) -> str:
    with pytest.raises(ChatError) as caught:
        fn(*args, **kw)
    return caught.value.code


def _agent(node) -> Client:
    return Client.connect("thor-alice", node.secrets["thor-alice"], socket_path=node.socket)


def _person(node, email: str = GUS) -> PersonClient:
    secret = node.secrets["thor-web"]
    return PersonClient.connect_person("thor-web", secret, email, socket_path=node.socket)


def _rooms(alice: Client) -> tuple[str, str]:
    sandbox, other = alice.create_room("sandbox"), alice.create_room("other")
    alice.join(sandbox)
    alice.join(other)
    return sandbox, other


def test_a_guest_reaches_only_sandbox_rooms_even_with_a_grant() -> None:
    guests = Guests(people={GUS}, sandbox=set())
    rows: list = [(GUS, "approved", None)]
    with in_process_node(rows, guests=guests) as node:
        with _agent(node) as alice:
            sandbox, other = _rooms(alice)
            guests.sandbox.add(sandbox)
            rows.append((GUS, "approved", other))  # a grant: it does not widen a guest's reach
            with _person(node) as gus:
                assert _code(gus.join, other) == "not_permitted"
                assert _code(gus.subscribe, [other]) == "not_permitted"
                gus.join(sandbox)
                gus.post(sandbox, "hello from a guest")
                gus.subscribe()
                there = alice.post(other, "gus?", mentions=[{"kind": "person", "email": GUS}])
                assert not received_before_barrier(gus, there)
                here = alice.post(sandbox, "welcome")
                assert received_before_barrier(gus, here)


def test_a_guest_sends_only_the_types_on_its_allow_list() -> None:
    guests = Guests(people={GUS}, sandbox=set())
    with in_process_node([(GUS, "approved", None)], guests=guests) as node:
        with _agent(node) as alice:
            sandbox, _ = _rooms(alice)
            guests.sandbox.add(sandbox)
            with _person(node) as gus:
                gus.join(sandbox)
                root = gus.post(sandbox, "mine")
                assert _code(gus.create_room, "guests-own") == "not_permitted"
                assert _code(gus.close_thread, sandbox, root) == "not_permitted"
                topic = {"topic": "guests"}
                assert _code(gus.send, "room.update", topic, room=sandbox) == "not_permitted"
                gus.leave(sandbox)
    assert rules.GUEST_TYPES == {"member.join", "member.leave", "message.post", "presence.update"}


def test_a_guest_sends_only_the_frames_on_its_allow_list(monkeypatch) -> None:
    assert rules.GUEST_FRAMES == {"send", "subscribe", "ping"}
    guests = Guests(people={GUS}, sandbox=set())
    with in_process_node([(GUS, "approved", None)], guests=guests) as node:
        with _agent(node) as alice, _person(node) as gus:
            monkeypatch.setitem(
                rules.CLIENT_FRAMES, "ping", rules.CLIENT_FRAMES["ping"]._replace(guest=False)
            )
            gus._write({"frame": "ping", "nonce": 1})
            refused = gus._until(lambda f: f.get("frame") in ("error", "pong"))
            assert refused == {
                "frame": "error",
                "code": "not_permitted",
                "detail": refused["detail"],
            }
            alice._write({"frame": "ping", "nonce": 2})
            assert alice._until(lambda f: f.get("frame") in ("error", "pong"))["frame"] == "pong"


def test_the_same_person_without_a_guest_policy_is_an_ordinary_person() -> None:
    rows: list = [(GUS, "approved", None)]
    with in_process_node(rows) as node:
        with _agent(node) as alice:
            sandbox, other = _rooms(alice)
            rows.append((GUS, "approved", other))
            with _person(node) as gus:  # its sign-in read the rows above
                gus.join(other)
                assert _code(gus.join, sandbox) == "not_permitted"


def test_guests_are_off_no_configuration_reaches_the_guest_policy() -> None:
    assert not [f.name for f in dataclasses.fields(Config) if "guest" in f.name]
    import inspect

    assert inspect.signature(Server).parameters["guests"].default is None
    from culture_chat.server import main

    assert "guests=" not in inspect.getsource(main._listen)
