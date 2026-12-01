"""``Client.connect``'s wait for a node at start: what it retries, what it never retries.

Retried within the wait: no socket file yet, a socket file nothing accepts on, and a
connection the node closes before it answered the hello. Failed at once: anything
else the dial raises, and any answer to the hello (a refusal, or none in time).
"""

from __future__ import annotations

import os
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from culture_chat.client import NODE_RETRY, ChatError, Client, NodeUnavailable, WaitStopped
from culture_chat.protocol.framing import encode
from tests.server_support import short_dir


class _Time:
    """A clock that only the injected sleep moves."""

    def __init__(self) -> None:
        self.now, self.sleeps = 0.0, []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _connect(path: Path, fake: _Time, **kw) -> Client:
    kw.setdefault("wait", 2.0)
    kw.setdefault("timeout", 2.0)
    return Client.connect(
        "thor-bridge", "secret", socket_path=path, clock=fake.clock, sleep=fake.sleep, **kw
    )


class _Listener:
    """A fake node on ``path``: the n-th connection gets the n-th scripted answer.

    ``"close"`` closes the connection at once; ``"silent"`` reads the hello and never
    answers; a dict is sent as the answer to the hello.
    """

    def __init__(self, path: Path, answers: list) -> None:
        self.answers, self.accepted, self.held = list(answers), 0, []
        self.done = threading.Event()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen()
        self.sock.settimeout(0.05)  # so the thread sees ``done`` (a close does not wake accept)
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self) -> None:
        while self.answers and not self.done.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            conn.settimeout(10)
            self.accepted += 1
            self.held.append(conn)
            answer = self.answers.pop(0)
            if answer == "close":
                conn.close()
                continue
            conn.recv(65536)  # the hello
            if answer != "silent":
                conn.sendall(encode(answer))

    def close(self) -> None:
        self.done.set()
        self.thread.join(timeout=10)
        self.sock.close()
        for conn in self.held:
            conn.close()


@contextmanager
def _node(answers: list) -> Iterator[tuple[Path, _Listener]]:
    with short_dir() as base:
        path = base / "node.sock"
        listener = _Listener(path, answers)
        listener.thread.start()
        try:
            yield path, listener
        finally:
            listener.close()


WELCOME = {"frame": "welcome", "node": "thor"}


def test_connect_retries_about_every_quarter_second_for_the_bounded_wait(tmp_path):
    fake, lines = _Time(), []
    with pytest.raises(NodeUnavailable) as err:
        _connect(tmp_path / "none.sock", fake, log=lines.append)
    assert "no node answers on" in str(err.value)
    assert fake.sleeps == [NODE_RETRY] * 8
    assert len(lines) == 1  # said once that it is waiting


def test_connect_without_a_wait_fails_at_once(tmp_path):
    fake = _Time()
    with pytest.raises(NodeUnavailable):
        _connect(tmp_path / "none.sock", fake, wait=0.0)
    assert fake.sleeps == []


@pytest.mark.parametrize("wait", [float("nan"), float("inf"), float("-inf"), -1.0, -0.001])
def test_a_wait_that_is_not_a_finite_number_from_zero_is_refused(tmp_path, wait):
    fake = _Time()
    with pytest.raises(ValueError, match="wait"):
        _connect(tmp_path / "none.sock", fake, wait=wait)
    assert fake.sleeps == []


def test_a_stop_before_the_first_try_ends_the_wait_without_dialling(tmp_path):
    fake = _Time()
    with _node([WELCOME]) as (path, listener):
        with pytest.raises(WaitStopped):
            _connect(path, fake, stopped=lambda: True)
    assert listener.accepted == 0
    assert fake.sleeps == []


def test_a_stop_during_the_wait_ends_it_after_that_sleep(tmp_path):
    fake = _Time()

    def stopped() -> bool:
        return len(fake.sleeps) >= 2  # the signal lands during the second sleep

    with pytest.raises(WaitStopped):
        _connect(tmp_path / "none.sock", fake, wait=600.0, stopped=stopped)
    assert fake.sleeps == [NODE_RETRY, NODE_RETRY]


def _too_long(base: Path) -> Path:
    return base / ("x" * 200)


def _directory(base: Path) -> Path:
    (base / "adir").mkdir()
    return base / "adir"


def _regular_file(base: Path) -> Path:
    (base / "afile").write_text("not a socket")
    return base / "afile"


def _no_permission(base: Path) -> Path:
    path = base / "locked.sock"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.close()
    os.chmod(path, 0)
    return path


@pytest.mark.parametrize("make", [_too_long, _directory, _regular_file, _no_permission])
def test_a_dial_error_that_is_not_no_node_yet_fails_at_once(make):
    if make is _no_permission and os.geteuid() == 0:
        pytest.skip("root is not refused by a file mode")
    fake = _Time()
    with short_dir() as base:
        path = make(base)
        with pytest.raises(NodeUnavailable) as err:
            _connect(path, fake, wait=600.0)
    assert str(err.value).startswith("no node answers on ")
    assert fake.sleeps == []


def _stale_socket(base: Path) -> Path:
    path = base / "stale.sock"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.close()  # the file stays, nothing accepts: a node that was killed
    return path


def _missing_directory(base: Path) -> Path:
    return base / "run" / "node.sock"  # the node creates its directory when it starts


@pytest.mark.parametrize("make", [_stale_socket, _missing_directory])
def test_no_node_yet_is_retried_for_the_whole_wait(make):
    fake = _Time()
    with short_dir() as base:
        path = make(base)
        with pytest.raises(NodeUnavailable):
            _connect(path, fake)
    assert fake.sleeps == [NODE_RETRY] * 8


def test_a_connection_closed_before_the_hello_is_answered_is_retried():
    fake, lines = _Time(), []
    with _node(["close", WELCOME]) as (path, listener):
        with _connect(path, fake, log=lines.append) as client:
            assert client.node == "thor"
        assert listener.accepted == 2
    assert fake.sleeps == [NODE_RETRY]
    assert len(lines) == 1


def test_without_a_wait_a_connection_closed_before_the_hello_fails_as_before():
    fake = _Time()
    with _node(["close", WELCOME]) as (path, listener):
        with pytest.raises(NodeUnavailable):
            _connect(path, fake, wait=0.0)
        assert listener.accepted == 1
    assert fake.sleeps == []


def test_a_refusal_is_an_answer_and_is_never_retried():
    fake = _Time()
    refusal = {"frame": "error", "code": "unauthenticated", "detail": "no such account"}
    with _node([refusal, WELCOME]) as (path, listener):
        with pytest.raises(ChatError) as err:
            _connect(path, fake, wait=600.0)
        assert listener.accepted == 1
    assert err.value.code == "unauthenticated"
    assert fake.sleeps == []


def test_a_hello_that_times_out_is_not_retried():
    fake = _Time()
    with _node(["silent", WELCOME]) as (path, listener):
        with pytest.raises(TimeoutError):
            _connect(path, fake, wait=600.0, timeout=0.3)
        assert listener.accepted == 1
    assert fake.sleeps == []
