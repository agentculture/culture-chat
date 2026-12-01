"""The bridge's control API client and its on-disk store, against the fake core."""

from __future__ import annotations

import os
import socket
import stat
import threading
from pathlib import Path

import pytest

from culture_chat.bridge import unixhttp
from culture_chat.bridge.core import CoreClient, CoreError, compatible, socket_path, version_problem
from culture_chat.bridge.store import BridgeStore, StoreError, default_token_dir
from tests.bridge_fake_core import FakeCore
from tests.server_support import short_dir

RUN = "thor-worker.run.01JDQ5V7M2K8X9Y0Z1A2B3C4D5"
TOKEN = "A" * 43


def test_the_socket_path_follows_the_culture_agents_rule():
    assert socket_path({"CULTURE_AGENTS_SOCKET": "/x/core.sock"}) == Path("/x/core.sock")
    assert socket_path({"XDG_RUNTIME_DIR": "/run/user/1"}) == Path(
        "/run/user/1/culture-agents/core.sock"
    )
    assert socket_path({"HOME": "/h"}) == Path("/h/.local/state/culture-agents/core.sock")
    assert default_token_dir({"HOME": "/h"}) == Path("/h/.local/state/culture-agents/tokens")
    assert default_token_dir({"XDG_STATE_HOME": "/s"}) == Path("/s/culture-agents/tokens")


@pytest.mark.parametrize(
    "server, ok",
    [
        ("4.0", True),
        ("4.1", True),
        ("4.7", True),
        ("4.10", True),
        ("3.9", False),
        ("3.3", False),
        ("5.0", False),
        ("x", False),
    ],
)
def test_version_compatibility(server, ok):
    assert compatible(server) is ok


@pytest.mark.parametrize(
    "server, words",
    [
        ("3.3", ("4.0", "3.3", "another major")),
        ("5.0", ("4.0", "5.0", "another major")),
        ("3.9", ("4.0", "3.9", "another major")),
    ],
)
def test_a_refused_core_is_named_with_both_versions(server, words):
    problem = version_problem(server)
    assert problem
    assert all(w in problem for w in words)


def test_a_core_of_an_older_minor_than_the_bridge_is_refused_naming_both_versions():
    problem = version_problem("4.1", client="4.2")
    assert problem
    assert all(w in problem for w in ("4.2", "4.1", "older"))
    assert version_problem("4.2", client="4.2") is None


@pytest.mark.parametrize("api", ["4.1", "4.7"])
def test_a_core_of_a_newer_minor_is_served(api):
    with short_dir() as base:
        core = FakeCore(base / "core.sock", api=api).start()
        try:
            client = CoreClient(core.path)
            assert client.version()["api_version"] == api
            assert client.node == "thor"
            assert [q[1] for q in core.requests] == ["/v1/version"]
        finally:
            core.stop()


@pytest.mark.parametrize("how", ["missing field", "extra field"])
def test_a_newer_minor_core_answer_that_breaks_the_vendored_schema_is_still_refused(how):
    """A 4.x core that answers a 4.0 caller in a shape the 4.0 schemas reject fails closed."""
    with short_dir() as base:
        core = FakeCore(base / "core.sock", api="4.1").start()
        try:
            body = {"agent_id": "thor-worker", "harness": "stub", "repo": "/srv/repo", "task": "t"}
            body["caller"] = {"kind": "agent", "id": "thor-alice"}
            client = CoreClient(core.path)
            run_id = client.submit(body)["run"]["id"]
            client.run(run_id)  # a valid 4.0 answer is served
            if how == "missing field":
                core.corrupt.add("run")
            else:
                core.extra["run"] = {"surprise": 1}
            with pytest.raises(CoreError) as err:
                client.run(run_id)
            assert err.value.code == "internal"
        finally:
            core.stop()


def test_a_core_of_another_major_is_refused_before_anything_is_sent():
    with short_dir() as base:
        core = FakeCore(base / "core.sock", api="3.3").start()
        try:
            client = CoreClient(core.path)
            with pytest.raises(CoreError) as err:
                client.submit({})
            assert err.value.code == "invalid"  # an invalid body is never sent ...
            with pytest.raises(CoreError) as err:
                client.run(RUN)
            assert err.value.code == "incompatible_version"
            assert core.requests == [("GET", "/v1/version", None)]  # ... and nothing else was
        finally:
            core.stop()


def test_no_core_is_unavailable():
    with short_dir() as base:
        client = CoreClient(base / "none.sock")
        with pytest.raises(CoreError) as err:
            client.version()
        assert err.value.code == "unavailable"


def _serve_once(path: Path, answer: bytes) -> threading.Thread:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)

    def run() -> None:
        conn, _ = server.accept()
        conn.recv(65536)
        conn.sendall(answer)
        conn.close()
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_an_answer_that_breaks_the_contract_is_internal_and_never_used():
    with short_dir() as base:
        body = b'{"api_version": "4.0", "node": "thor"}'  # core_version is missing
        head = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body)
        _serve_once(base / "c.sock", head + body)
        client = CoreClient(base / "c.sock")
        with pytest.raises(CoreError) as err:
            client.version()
        assert err.value.code == "internal"


def test_a_chunked_answer_is_read_whole():
    with short_dir() as base:
        answer = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            b'5\r\n{"a":\r\n3\r\n 1}\r\n0\r\n\r\n'
        )
        _serve_once(base / "c.sock", answer)
        status, headers, body = unixhttp.request(str(base / "c.sock"), "GET", "/v1/version")
        assert (status, body) == (200, b'{"a": 1}')
        socket_path = str(base / "c.sock")
        with pytest.raises(ValueError):
            unixhttp.request(socket_path, "GET", "/v1 x")


def test_tokens_are_kept_one_file_per_run_owner_only(tmp_path):
    store = BridgeStore(tmp_path / "state", tmp_path / "tokens")
    store.save_token(RUN, TOKEN)
    assert store.token(RUN) == TOKEN
    assert stat.S_IMODE(os.stat(tmp_path / "tokens").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tmp_path / "tokens" / RUN).st_mode) == 0o600
    with pytest.raises(StoreError):
        store.save_token("../escape", TOKEN)
    with pytest.raises(StoreError):
        store.save_token(RUN, "short")
    store.forget_token(RUN)
    assert store.token(RUN) is None


def test_the_switch_counts_and_audit(tmp_path):
    store = BridgeStore(tmp_path / "state", tmp_path / "tokens")
    assert store.pass_replies() is True
    store.set_pass_replies(False)
    assert store.pass_replies() is False
    store.not_passed("not_owner", run_id=RUN, sender="thor-bob")
    store.not_passed("not_owner", run_id=RUN, sender="thor-carol")
    store.not_passed("replies_off", run_id=RUN, sender="thor-alice")
    assert store.counts() == {"not_owner": 2, "replies_off": 1}
    assert [line["sender"] for line in store.audit_lines()] == [
        "thor-bob",
        "thor-carol",
        "thor-alice",
    ]
    for name in ("settings.json", "counts.json", "audit.jsonl"):
        assert stat.S_IMODE(os.stat(tmp_path / "state" / name).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "state").st_mode) == 0o700
