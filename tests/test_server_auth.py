"""Sign-in with an account secret: refusals, the secret kept only as a hash, the key and socket."""

from __future__ import annotations

import json
import os
import stat

import pytest

from culture_chat.client import ChatError, Client
from culture_chat.server.accounts import Accounts
from tests.server_support import connect, running_node, short_dir, start_node, stop_node


def _refused(node, agent: str, secret: str) -> ChatError:
    with pytest.raises(ChatError) as caught:
        Client.connect(agent, secret, socket_path=node.socket, timeout=10.0)
    return caught.value


def test_a_wrong_secret_is_refused() -> None:
    with running_node() as node:
        assert _refused(node, "thor-alice", "x" * 32).code == "unauthenticated"


def test_an_unknown_agent_is_refused() -> None:
    with running_node() as node:
        assert _refused(node, "thor-nobody", "x" * 32).code == "unauthenticated"


def test_an_agent_of_another_node_is_refused_even_with_an_account() -> None:
    with running_node(agents=("thor-alice", "atlas-carol")) as node:
        err = _refused(node, "atlas-carol", node.secrets["atlas-carol"])
        assert err.code == "unauthenticated"


def test_a_suspended_account_is_refused() -> None:
    with running_node() as node:
        Accounts(node.state / "accounts.json").set_state("thor-bob", "suspended")
        assert _refused(node, "thor-bob", node.secrets["thor-bob"]).code == "suspended"


def test_the_secret_is_stored_only_as_a_hash_and_never_in_the_log() -> None:
    with running_node() as node:
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("secrets")
            alice.join(room)
            alice.post(room, "hello")
        secret = node.secrets["thor-alice"].encode()
        accounts = node.state / "accounts.json"
        assert secret not in accounts.read_bytes()
        assert stat.S_IMODE(accounts.stat().st_mode) == 0o600
        for path in node.state.iterdir():
            if path.is_file():
                assert secret not in path.read_bytes(), path


def test_accounts_verify_and_refuse_duplicates(tmp_path) -> None:
    accounts = Accounts(tmp_path / "accounts.json")
    secret = accounts.add("thor-dave")
    assert accounts.verify("thor-dave", secret) == "active"
    assert accounts.verify("thor-dave", secret + "x") is None
    with pytest.raises(ValueError):
        accounts.add("thor-dave")
    with pytest.raises(ValueError):
        accounts.add("Not A Mesh Id")
    listed = accounts.list()
    assert listed == [{"agent": "thor-dave", "state": "active"}]
    assert "hash" not in json.dumps(listed)


def test_node_key_and_socket_are_owner_only_and_the_key_survives_a_restart() -> None:
    with running_node() as node:
        key = node.state / "node.key"
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
        assert stat.S_IMODE(node.state.stat().st_mode) == 0o700
        assert stat.S_IMODE(node.socket.stat().st_mode) == 0o600
        assert stat.S_IMODE(node.socket.parent.stat().st_mode) == 0o700
        first_key, first_epoch = node.ready["public_key"], node.ready["epoch"]
        socket, state = node.socket, node.state
        stop_node(node.proc)
        proc = start_node("thor", socket, state)
        try:
            from tests.server_support import _read_line

            ready = json.loads(_read_line(proc, 20))
            assert ready["public_key"] == first_key
            assert ready["epoch"] != first_epoch
        finally:
            stop_node(proc)
            proc.stdout.close()
            proc.stderr.close()


def test_a_key_readable_by_others_stops_the_node() -> None:
    with short_dir() as base:
        state = base / "state"
        state.mkdir(mode=0o700)
        key = state / "node.key"
        key.write_bytes(b"not a key")
        os.chmod(key, 0o644)
        proc = start_node("thor", base / "node.sock", state)
        try:
            assert proc.wait(timeout=20) == 2
            assert b"node.key" in proc.stderr.read()
        finally:
            stop_node(proc)
            proc.stdout.close()
            proc.stderr.close()


def test_a_second_node_on_the_same_state_is_refused() -> None:
    with running_node() as node:
        proc = start_node("thor", node.socket.parent / "other.sock", node.state)
        try:
            assert proc.wait(timeout=20) == 2
        finally:
            stop_node(proc)
            proc.stdout.close()
            proc.stderr.close()


def _raw_first_answer(node, payload: bytes) -> dict:
    import socket

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(str(node.socket))
        try:
            sock.sendall(payload)
        except BrokenPipeError:
            pass
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.split(b"\n", 1)[0])


def test_a_hello_of_another_protocol_version_is_refused() -> None:
    with running_node() as node:
        hello = {"frame": "hello", "protocol": 3, "as": {"kind": "agent", "id": "thor-alice"}}
        answer = _raw_first_answer(node, json.dumps(hello).encode() + b"\n")
        assert answer == {
            "frame": "error",
            "code": "unsupported_version",
            "detail": "this node speaks client protocol 1 and 2",
        }


def test_a_first_frame_that_is_not_hello_or_not_json_is_refused() -> None:
    with running_node() as node:
        assert _raw_first_answer(node, b'{"frame":"ping","nonce":1}\n')["code"] == "invalid"
        assert _raw_first_answer(node, b"not json\n")["code"] == "invalid"


def test_a_line_over_1_mib_is_refused_as_too_large() -> None:
    with running_node() as node:
        answer = _raw_first_answer(node, b"x" * (1024 * 1024 + 10) + b"\n")
        assert answer["code"] == "too_large"
