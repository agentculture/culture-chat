"""The web program listens on a Unix socket only its user can open, and on nothing else.

What a test can show: the socket's mode is 0600 in a directory of mode 0700 owned by the
program's user, a wider directory stops the start, and the running process holds no TCP
listener. That another user's connection is then refused is the kernel's file-mode check; no
test here runs as a second user, so that refusal itself is not exercised.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
from pathlib import Path

from tests.server_support import short_dir
from tests.web_support import exchange, running_web, web_command, web_env


def tcp_listeners(pid: int) -> set[int]:
    """The socket inodes of ``pid`` that are TCP listeners (IPv4 or IPv6), from ``/proc``."""
    inodes = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            target = os.readlink(fd)
        except OSError:
            continue
        if target.startswith("socket:["):
            inodes.add(int(target[8:-1]))
    listening = set()
    for table in ("tcp", "tcp6"):
        path = Path(f"/proc/{pid}/net/{table}")
        if not path.exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            cols = line.split()
            if cols[3] == "0A":  # TCP_LISTEN
                listening.add(int(cols[9]))
    return inodes & listening


def test_the_tcp_listener_check_finds_a_planted_listener() -> None:
    with socket.create_server(("127.0.0.1", 0)) as planted:
        found = tcp_listeners(os.getpid())
        assert os.fstat(planted.fileno()).st_ino in found


def test_the_socket_is_0600_in_a_private_directory_and_no_tcp_listener_exists() -> None:
    with running_web(Path("/nonexistent/node.sock"), web_env(None, None), {}) as web:
        mode = web.socket.lstat().st_mode
        assert stat.S_ISSOCK(mode)
        assert stat.S_IMODE(mode) == 0o600
        parent = web.socket.parent.stat()
        assert stat.S_IMODE(parent.st_mode) == 0o700
        assert parent.st_uid == os.getuid()
        assert tcp_listeners(web.proc.pid) == set()
        assert exchange(web.socket, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n").status == 200
        assert web.ready["listen"] == str(web.socket)
        assert web.ready["proof"] is None


def _start(listen: Path, conf: Path) -> subprocess.CompletedProcess:
    conf.write_text("{}")
    return subprocess.run(
        web_command(listen, conf, Path("/nonexistent/node.sock")),
        env=web_env(None, None),
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_a_directory_wider_than_0700_stops_the_start() -> None:
    with short_dir() as base:
        for mode in (0o750, 0o705, 0o711, 0o777):
            wide = base / f"wide{mode:o}"
            wide.mkdir()
            os.chmod(wide, mode)
            done = _start(wide / "web.sock", base / "web.json")
            assert done.returncode == 2, done.stderr
            assert f"{mode:04o}" in done.stderr
            assert str(wide) in done.stderr
            assert not (wide / "web.sock").exists()


def test_a_missing_directory_is_made_0700() -> None:
    with short_dir() as base:
        os.chmod(base, 0o700)
        listen = base / "made" / "web.sock"
        conf = base / "web.json"
        conf.write_text("{}")
        proc = subprocess.Popen(
            web_command(listen, conf, Path("/nonexistent/node.sock")),
            env=web_env(None, None),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            line = proc.stdout.readline()
            assert json.loads(line)["listen"] == str(listen)
            assert stat.S_IMODE(listen.parent.stat().st_mode) == 0o700
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()


def test_a_path_held_by_a_file_or_a_live_socket_is_refused() -> None:
    with short_dir() as base:
        os.chmod(base, 0o700)
        conf = base / "web.json"
        held = base / "file.sock"
        held.write_text("not a socket")
        done = _start(held, conf)
        assert done.returncode == 2
        assert "not a socket" in done.stderr
        live = base / "live.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as other:
            other.bind(str(live))
            other.listen(1)
            done = _start(live, conf)
        assert done.returncode == 2
        assert "already listening" in done.stderr
