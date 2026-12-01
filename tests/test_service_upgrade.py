"""Acceptance: install, upgrade and roll back with two real wheels; the stored chat stays readable.

The wheels are built locally and installed into temporary virtual environments
(``--no-deps``; this machine has no index). No real unit manager is used: ``systemctl`` is a
recording fake, and crash restarts are emulated by a supervisor that reads the unit's own
``Restart=`` and ``ExecStart=`` lines. After a reboot is NOT VERIFIED here (docs/service.md).
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
from pathlib import Path

import pytest

from culture_chat.client import Client
from culture_chat.server.accounts import Accounts
from culture_chat.service import units
from tests.server_support import short_dir, stop_node
from tests.service_support import (
    build_wheel,
    calls,
    cli,
    lend_dependencies,
    listening,
    plant_systemctl,
    run_node,
)

BRIDGE = ["--bridge-agent", "thor-bridge"]


@pytest.fixture(scope="module")
def wheels(tmp_path_factory):
    base = tmp_path_factory.mktemp("wheels")
    return build_wheel(base, "0.11.1"), build_wheel(base, "0.11.2")


def _node_args(base: Path) -> list[str]:
    return [
        "--node", "thor", "--unit-dir", str(base / "units"), "--root", str(base / "root"),
        "--state-dir", str(base / "state"), "--socket", str(base / "run" / "node.sock"),
    ]  # fmt: skip


def _version(root: Path) -> str:
    out = subprocess.run(
        [str(root / "current" / "bin" / "culture-chat"), "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.split()[-1]


def _rooms_and_text(base: Path, secret: str, room: str | None) -> tuple[str, list[str]]:
    """Run the current build's node on the state, post once if asked, read all text back."""
    proc = run_node(
        base / "root" / "current" / "bin" / "culture-chat", "thor",
        base / "run" / "node.sock", base / "state",
    )  # fmt: skip
    try:
        with Client.connect("thor-alice", secret, socket_path=base / "run" / "node.sock") as c:
            rid = room or c.create_room("general")
            c.join(rid)
            return rid, [e["data"].get("text") for e in c.history(rid) if "text" in e["data"]]
    finally:
        stop_node(proc)


def test_install_upgrade_and_roll_back_keep_rooms_and_messages(wheels, monkeypatch) -> None:
    old, new = wheels
    with short_dir() as base:
        log = plant_systemctl(base, monkeypatch)
        secret = Accounts(base / "state" / "accounts.json").add("thor-alice")
        args = _node_args(base)
        root = base / "root"

        def step(*verb: str) -> subprocess.CompletedProcess:
            extra = [] if verb[0] == "rollback" else ["--installer-arg=--no-deps"]
            extra += BRIDGE if verb[0] == "install" else ["--settle", "0"]
            with listening(base / "run" / "node.sock"):  # the started node's socket accepts
                out = cli("service", *verb, *args, *extra, "--apply")
            assert out.returncode == 0, out.stderr
            lend_dependencies(root)
            return out

        step("install", "--wheel", str(old))
        assert _version(root) == "0.11.1"
        room, texts = _rooms_and_text(base, secret, None)
        proc = run_node(root / "current" / "bin" / "culture-chat", "thor",
                        base / "run" / "node.sock", base / "state")  # fmt: skip
        with Client.connect("thor-alice", secret, socket_path=base / "run" / "node.sock") as c:
            c.join(room)
            c.post(room, "written by 0.11.1")
        stop_node(proc)

        log.unlink()
        step("upgrade", "--wheel", str(new))
        assert _version(root) == "0.11.2"
        assert (root / "previous").resolve().parent.name == "0.11.1"
        assert calls(log)[:2] == [
            "--user stop culture-chat-bridge-thor.service",
            "--user stop culture-chat-server-thor.service",
        ]
        assert calls(log)[-4:] == [
            "--user start culture-chat-server-thor.service",
            "--user start culture-chat-bridge-thor.service",
            "--user is-active culture-chat-server-thor.service",
            "--user is-active culture-chat-bridge-thor.service",
        ]
        _, texts = _rooms_and_text(base, secret, room)
        assert "written by 0.11.1" in texts

        step("rollback")
        assert _version(root) == "0.11.1"
        _, texts = _rooms_and_text(base, secret, room)
        assert "written by 0.11.1" in texts
        assert (root / "releases" / "0.11.2").is_dir()  # the newer build is kept


def test_a_failed_start_after_upgrade_returns_to_the_older_build(wheels, monkeypatch) -> None:
    old, new = wheels
    with short_dir() as base:
        plant_systemctl(base, monkeypatch)
        args = _node_args(base) + ["--installer-arg=--no-deps", "--apply"]
        assert cli("service", "install", "--wheel", str(old), *args, *BRIDGE).returncode == 0
        monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "start culture-chat-server")
        out = cli("service", "upgrade", "--wheel", str(new), *args, "--settle", "0")
        assert out.returncode == 2
        assert "hint:" in out.stderr
        assert _version(base / "root") == "0.11.1"


def test_a_unit_not_active_after_the_upgrade_returns_to_the_older_build(wheels, monkeypatch):
    old, new = wheels
    with short_dir() as base:
        log = plant_systemctl(base, monkeypatch)
        args = _node_args(base) + ["--installer-arg=--no-deps", "--apply"]
        assert cli("service", "install", "--wheel", str(old), *args, *BRIDGE).returncode == 0
        monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "is-active culture-chat-server")
        log.unlink()
        out = cli("service", "upgrade", "--wheel", str(new), *args, "--settle", "0")
        assert out.returncode == 2
        assert "not active" in out.stderr
        assert _version(base / "root") == "0.11.1"
        assert calls(log)[-2:] == [  # put back on the older build, then started again
            "--user start culture-chat-server-thor.service",
            "--user start culture-chat-bridge-thor.service",
        ]


def test_units_active_but_no_node_socket_after_the_upgrade_return_to_the_older_build(
    wheels, monkeypatch
):
    old, new = wheels
    with short_dir() as base:
        log = plant_systemctl(base, monkeypatch)
        args = _node_args(base) + ["--installer-arg=--no-deps", "--apply"]
        assert cli("service", "install", "--wheel", str(old), *args, *BRIDGE).returncode == 0
        log.unlink()
        out = cli("service", "upgrade", "--wheel", str(new), *args, "--settle", "0")
        assert out.returncode == 2
        sock = base / "run" / "node.sock"
        assert f"the node's socket {sock} does not accept a connection" in out.stderr
        assert _version(base / "root") == "0.11.1"
        assert calls(log)[-4:] == [  # both active, then put back on the older build and started
            "--user is-active culture-chat-server-thor.service",
            "--user is-active culture-chat-bridge-thor.service",
            "--user start culture-chat-server-thor.service",
            "--user start culture-chat-bridge-thor.service",
        ]


def test_upgrade_is_a_dry_run_by_default(wheels, monkeypatch) -> None:
    old, new = wheels
    with short_dir() as base:
        plant_systemctl(base, monkeypatch)
        args = _node_args(base)
        assert cli("service", "install", "--wheel", str(old), *args, "--apply", *BRIDGE,
                   "--installer-arg=--no-deps").returncode == 0  # fmt: skip
        out = cli("service", "upgrade", "--wheel", str(new), *args)
        assert out.returncode == 0
        assert "dry run" in out.stdout.lower()
        assert _version(base / "root") == "0.11.1"
        assert not (base / "root" / "releases" / "0.11.2").exists()


def test_the_server_comes_back_after_a_crash_under_its_units_own_restart_rule(
    wheels, monkeypatch
) -> None:
    """Emulated supervision: read Restart/ExecStart from the unit and apply them to a child."""
    old, _ = wheels
    with short_dir() as base:
        plant_systemctl(base, monkeypatch)
        secret = Accounts(base / "state" / "accounts.json").add("thor-alice")
        args = _node_args(base)
        assert cli("service", "install", "--wheel", str(old), *args, "--apply", *BRIDGE,
                   "--installer-arg=--no-deps").returncode == 0  # fmt: skip
        lend_dependencies(base / "root")
        text = (base / "units" / "culture-chat-server-thor.service").read_text()
        assert "Restart=on-failure" in text
        exec_line = next(x for x in text.splitlines() if x.startswith("ExecStart="))
        argv = shlex.split(exec_line.removeprefix("ExecStart=")) + ["--json"]
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        sock = base / "run" / "node.sock"

        def spawn() -> subprocess.Popen:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    Client.connect("thor-alice", secret, socket_path=sock, timeout=2).close()
                    return proc
                except Exception:  # noqa: BLE001 - still starting
                    time.sleep(0.1)
            raise TimeoutError("node did not come up")

        proc = spawn()
        with Client.connect("thor-alice", secret, socket_path=sock) as c:
            room = c.create_room("general")
            c.join(room)
            c.post(room, "before the crash")
        proc.send_signal(signal.SIGKILL)  # a crash, not a stop
        assert proc.wait(timeout=10) != 0  # Restart=on-failure applies to this exit
        proc = spawn()  # what the unit's restart does
        try:
            with Client.connect("thor-alice", secret, socket_path=sock) as c:
                c.join(room)
                assert "before the crash" in [e["data"].get("text") for e in c.history(room)]
        finally:
            stop_node(proc)
            proc.stdout.close()
            proc.stderr.close()
        assert units.RESTART_SEC == 5
