"""The Python client's query methods and the CLI verbs over them (t7).

The frames themselves are tested on the wire in ``tests/test_queries*.py``; this is what the
client and the CLI do with them: read every page, map a refusal, print without escapes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from culture_chat.client import ChatError, Client
from culture_chat.query_client import Queries, QueryClient
from tests.person_support import ANN, add_person, grant, open_person, person_node
from tests.server_support import connect, running_node

NOTHING = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"


def _query(node, name: str = "thor-alice") -> QueryClient:
    return QueryClient.connect(name, node.secrets[name], socket_path=node.socket, timeout=10.0)


def test_a_query_client_reads_all_five_answers() -> None:
    with running_node() as node, _query(node) as alice:
        assert alice.welcome["protocol"] == 2
        room = alice.create_room("general", title="General")
        alice.join(room)
        alone = alice.post(room, "nobody answers")
        alice.set_presence("online", status="here")
        assert [(r["id"], r["joined"], r["title"]) for r in alice.rooms()] == [
            (room, True, "General")
        ]
        assert alice.members(room) == [
            {"participant": {"kind": "agent", "id": "thor-alice"}, "state": "joined"}
        ]
        found = alice.threads(room)
        assert [(t["root"], t["replies"]) for t in found] == [(alone, 0)]
        assert alice.threads(room, started=True) == []
        assert [(p["participant"]["id"], p["status"]) for p in alice.presence()] == [
            ("thor-alice", "here")
        ]
        assert alice.peers() == []


def test_the_methods_read_every_page_and_events_wait_in_the_inbox() -> None:
    with running_node() as node, _query(node) as alice:
        made = [alice.create_room(f"r{n:03d}") for n in range(7)]
        alice.join(made[0])
        pages = list(alice.pages("rooms", limit=3))
        assert [len(p["rooms"]) for p in pages] == [3, 3, 1]
        assert [r["id"] for r in alice.rooms()] == made
        alice.subscribe()
        join = alice.join(made[1])
        alice.rooms()  # a query between the send and the event keeps the event for next_event
        assert alice.wait_for(lambda f: f["event"]["id"] == join)["event"]["id"] == join


def test_a_refusal_is_a_chat_error_and_a_hidden_room_reads_as_absent(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn, agents=("thor-alice", "thor-web")) as node:
        with connect(node, "thor-alice") as alice:
            secret, shown = alice.create_room("secret"), alice.create_room("shown")
        grant(pg_conn, ANN, shown)
        with open_person(node, ANN) as ann:
            assert isinstance(ann, Queries)
            assert [r["id"] for r in ann.rooms()] == [shown]
            codes = []
            for room in (secret, NOTHING):
                with pytest.raises(ChatError) as caught:
                    ann.members(room)
                codes.append((caught.value.code, caught.value.detail))
            assert codes[0] == codes[1]
            assert codes[0][0] == "not_permitted"
            with pytest.raises(ChatError) as caught:
                ann.peers()
            assert caught.value.code == "not_permitted"


def test_a_version_1_client_has_no_query_methods() -> None:
    assert not any(
        hasattr(Client, name) for name in ("rooms", "members", "threads", "presence", "peers")
    )


def _cli(node, agent: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        env=dict(os.environ, **node.env(agent)),
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_cli_verbs_print_what_the_node_answers() -> None:
    with running_node() as node:
        made = _cli(
            node, "thor-alice", "rooms", "create", "general", "--title", "General", "--json"
        )
        room = json.loads(made.stdout)["room"]
        assert _cli(node, "thor-alice", "rooms", "join", room).returncode == 0
        with connect(node, "thor-alice") as alice:
            root = alice.post(room, "unanswered")
        listed = _cli(node, "thor-alice", "rooms", "list", "--json")
        assert [r["id"] for r in json.loads(listed.stdout)] == [room]
        assert "joined" in _cli(node, "thor-alice", "rooms", "list").stdout
        members = _cli(node, "thor-alice", "rooms", "members", room, "--json")
        assert json.loads(members.stdout)[0]["state"] == "joined"
        threads = _cli(node, "thor-alice", "rooms", "threads", room, "--json")
        assert [(t["root"], t["replies"]) for t in json.loads(threads.stdout)] == [(root, 0)]
        assert root in _cli(node, "thor-alice", "rooms", "threads", room).stdout
        assert (
            _cli(node, "thor-alice", "rooms", "threads", room, "--started").stdout.strip()
            == "(no threads)"
        )
        assert _cli(node, "thor-alice", "presence", "list", "--json").returncode == 0
        peers = _cli(node, "thor-alice", "peers", "list", "--json")
        assert (peers.returncode, json.loads(peers.stdout)) == (0, [])
        refused = _cli(node, "thor-alice", "rooms", "members", NOTHING)
        assert refused.returncode == 1
        assert "unknown_room" in refused.stderr
