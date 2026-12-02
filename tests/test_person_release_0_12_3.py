"""The before state, checked against culture-chat 0.12.3 as released (spec: the release check).

The wheel is built from the release commit (``tests/release_support.py``), unpacked, and its
own node is run from it: a hello naming a person is refused at either protocol number, and the
contract it ships has no query frame and knows only client protocol 1.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from culture_chat.server.accounts import Accounts
from tests.release_support import released_wheel
from tests.server_support import READY_TIMEOUT, _read_line, short_dir, stop_node

PERSON = {"email": "ann@example.com", "proof": "private_network"}


@pytest.fixture(scope="module")
def released(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("released-0.12.3")
    wheel = released_wheel(base)
    unpacked = base / "unpacked"
    with zipfile.ZipFile(wheel) as zipped:
        zipped.extractall(unpacked)
    return unpacked


def _env(unpacked: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "CULTURE_CHAT_PG_DSN"}
    env["PYTHONPATH"] = str(unpacked)  # ahead of this checkout's editable install
    return env


def _run(unpacked: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        cwd=unpacked,
        env=_env(unpacked),
        capture_output=True,
        text=True,
        check=False,
    )


def _answer(sock_path: Path, frame: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(str(sock_path))
        sock.sendall(json.dumps(frame).encode() + b"\n")
        return json.loads(sock.makefile("rb").readline())


def test_the_unpacked_release_is_0_12_3(released) -> None:
    done = _run(released, "--version")
    assert done.returncode == 0, done.stderr
    assert done.stdout.split()[-1] == "0.12.3"


def test_0_12_3_refuses_a_hello_naming_a_person(released) -> None:
    with short_dir() as base:
        state, sock = base / "state", base / "run" / "node.sock"
        accounts = Accounts(state / "accounts.json")
        secret = accounts.add("thor-web")
        cmd = [sys.executable, "-m", "culture_chat", "server", "run", "--node", "thor"]
        cmd += ["--socket", str(sock), "--state-dir", str(state), "--json"]
        proc = subprocess.Popen(
            cmd, cwd=released, env=_env(released), stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        try:
            json.loads(_read_line(proc, READY_TIMEOUT))
            hello = {"frame": "hello", "as": {"kind": "agent", "id": "thor-web"}}
            hello["credential"] = secret
            v2 = _answer(sock, dict(hello, protocol=2, person=PERSON))
            assert v2["frame"] == "error"
            assert v2["code"] == "unsupported_version"
            v1 = _answer(sock, dict(hello, protocol=1, person=PERSON))
            assert v1["frame"] == "error"
            assert v1["code"] == "invalid"
            as_person = dict(
                hello, protocol=1, **{"as": {"kind": "person", "email": PERSON["email"]}}
            )
            assert _answer(sock, as_person)["frame"] == "error"
            assert _answer(sock, dict(hello, protocol=1))["frame"] == "welcome"  # agents work
        finally:
            stop_node(proc)
            proc.stdout.close()
            proc.stderr.close()


def test_the_0_12_3_contract_has_no_query_frame_and_only_client_protocol_1(released) -> None:
    client = json.loads((released / "culture_chat" / "_contract" / "client.json").read_text())
    frames = set(client["$defs"])
    assert frames == {
        "hello", "welcome", "send", "sent", "subscribe", "event", "caught_up", "error", "ping",
        "pong",
    }  # fmt: skip
    assert not any("query" in name for name in frames)
    assert client["$defs"]["hello"]["properties"]["protocol"] == {"const": 1}
    assert "person" not in client["$defs"]["hello"]["properties"]
