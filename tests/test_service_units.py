"""``culture-chat service``: the units, the dry-run default and the systemctl calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from culture_chat.service import units
from tests.service_support import calls, cli, listening, plant_systemctl


def test_server_unit_restarts_after_a_crash_and_starts_at_boot() -> None:
    text = units.render_server("thor", Path("/opt/cc"), Path("/st"), Path("/run/cc/node.sock"))
    assert "Restart=on-failure" in text
    assert "RestartSec=5" in text
    assert "WantedBy=default.target" in text
    assert (
        "ExecStart=/opt/cc/current/bin/culture-chat server run --node thor "
        "--socket /run/cc/node.sock --state-dir /st"
    ) in text
    assert "Type=simple" in text


def test_bridge_unit_follows_the_server_and_restarts() -> None:
    text = units.render_bridge(
        "thor", Path("/opt/cc"), Path("/st"), Path("/run/cc/node.sock"), "thor-bridge"
    )
    assert "After=culture-chat-server-thor.service" in text
    assert "Wants=culture-chat-server-thor.service" in text
    assert "Requires=" not in text  # the bridge must not take the server down with it
    assert "ExecStart=/opt/cc/current/bin/culture-chat bridge run --as thor-bridge\n" in text
    assert "Restart=on-failure" in text
    assert "WantedBy=default.target" in text
    assert "Environment=CULTURE_CHAT_SOCKET=/run/cc/node.sock" in text
    assert "EnvironmentFile=/st/bridge.env\n" in text  # required: no secret, no start


@pytest.mark.parametrize("bad", ["a b", "a%b", 'a"b', "a$b", "a\nb", "a\\b", "a;b", "a'b"])
def test_a_path_systemd_would_reinterpret_is_refused(bad: str) -> None:
    exe, state, secrets = Path("/opt") / bad, Path("/st"), Path("/s")
    with pytest.raises(units.UnitError):
        units.render_server("thor", exe, state, secrets)


@pytest.mark.parametrize("agent", ["odin-bridge", "thor", "thor-a b", "thor-x\n", "ann@x.org"])
def test_the_bridge_unit_takes_only_an_agent_of_its_own_node(agent: str) -> None:
    root, state, sock = Path("/opt"), Path("/st"), Path("/s.sock")
    with pytest.raises(units.UnitError):
        units.render_bridge("thor", root, state, sock, agent)


def test_the_server_unit_carries_the_link_listen_address_when_given() -> None:
    text = units.render_server(
        "thor", Path("/opt"), Path("/st"), Path("/s.sock"), listen="192.0.2.7:7701"
    )
    assert "--state-dir /st --listen 192.0.2.7:7701\n" in text
    assert "--listen" not in units.render_server("thor", Path("/opt"), Path("/st"), Path("/s"))


@pytest.mark.parametrize("bad", ["0.0.0.0", "a b:1", "[::1]:x", "1.2.3.4:70000", "h:1\n"])
def test_a_link_listen_address_systemd_or_the_node_would_misread_is_refused(bad: str) -> None:
    root, state, sock = Path("/opt"), Path("/st"), Path("/s")
    with pytest.raises(units.UnitError):
        units.render_server("thor", root, state, sock, listen=bad)


def test_a_release_label_with_a_trailing_newline_is_refused() -> None:
    from culture_chat.service import releases

    assert releases.venv_dir(Path("/r"), "0.11.1") == Path("/r/releases/0.11.1/venv")
    root = Path("/r")
    with pytest.raises(releases.ReleaseError):
        releases.venv_dir(root, "0.11.1\n")


def test_dry_run_is_the_default_and_changes_nothing(tmp_path: Path, monkeypatch) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    unit_dir = tmp_path / "units"
    root = tmp_path / "root"
    out = cli(
        "service", "install", "--node", "thor", "--unit-dir", str(unit_dir),
        "--root", str(root), "--state-dir", str(tmp_path / "st"),
        "--socket", str(tmp_path / "s.sock"), "--bridge-agent", "thor-bridge", "--json",
    )  # fmt: skip
    assert out.returncode == 0, out.stderr
    report = json.loads(out.stdout)
    assert report["dry_run"] is True
    assert not unit_dir.exists()
    assert not root.exists()
    assert calls(log) == []
    assert any("culture-chat-server-thor.service" in step for step in report["steps"])


def test_install_apply_writes_both_units_and_enables_them(tmp_path: Path, monkeypatch) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    unit_dir = tmp_path / "units"
    args = [
        "service", "install", "--node", "thor", "--unit-dir", str(unit_dir),
        "--root", str(tmp_path / "root"), "--state-dir", str(tmp_path / "st"),
        "--socket", str(tmp_path / "s.sock"), "--bridge-agent", "thor-bridge", "--apply", "--json",
    ]  # fmt: skip
    assert cli(*args).returncode == 0
    first = {p.name: p.read_text() for p in unit_dir.iterdir()}
    assert sorted(first) == ["culture-chat-bridge-thor.service", "culture-chat-server-thor.service"]
    assert cli(*args).returncode == 0  # idempotent: the same content again
    assert {p.name: p.read_text() for p in unit_dir.iterdir()} == first
    lines = calls(log)
    assert "--user daemon-reload" in lines
    assert "--user enable culture-chat-server-thor.service" in lines
    assert "--user enable culture-chat-bridge-thor.service" in lines
    assert not any(" start " in f" {line} " for line in lines)  # install does not start


def test_a_dev_checkout_root_is_refused(tmp_path: Path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    out = cli(
        "service", "install", "--node", "thor", "--unit-dir", str(tmp_path / "u"),
        "--root", str(tmp_path / "proj" / ".venv" / "cc"), "--apply",
    )  # fmt: skip
    assert out.returncode == 1
    assert "hint:" in out.stderr
    assert not (tmp_path / "u").exists()


def test_start_stop_and_uninstall_order_and_keep_the_state(tmp_path: Path, monkeypatch) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    unit_dir, state = tmp_path / "units", tmp_path / "st"
    state.mkdir(mode=0o700)
    (state / "node.db").write_text("rooms")
    common = ["--node", "thor", "--unit-dir", str(unit_dir), "--state-dir", str(state)]
    common += ["--root", str(tmp_path / "root"), "--socket", str(tmp_path / "s.sock")]
    bridge = ["--bridge-agent", "thor-bridge"]
    assert cli("service", "install", *common, *bridge, "--apply").returncode == 0
    log.unlink()
    with listening(tmp_path / "s.sock"):  # the node's socket accepts: the start passes
        assert cli("service", "start", *common, "--settle", "0", "--apply").returncode == 0
    assert calls(log) == [
        "--user start culture-chat-server-thor.service",
        "--user start culture-chat-bridge-thor.service",
        "--user is-active culture-chat-server-thor.service",
        "--user is-active culture-chat-bridge-thor.service",
    ]
    log.unlink()
    assert cli("service", "stop", *common, "--apply").returncode == 0
    assert calls(log) == [
        "--user stop culture-chat-bridge-thor.service",
        "--user stop culture-chat-server-thor.service",
    ]
    assert cli("service", "uninstall", *common, "--apply").returncode == 0
    assert list(unit_dir.iterdir()) == []
    assert (state / "node.db").read_text() == "rooms"
    assert cli("service", "uninstall", *common, "--apply").returncode == 0  # friendly no-op


def _args(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--node", "thor", "--unit-dir", str(tmp_path / "units"), "--root", str(tmp_path / "root"),
        "--state-dir", str(tmp_path / "st"), "--socket", str(tmp_path / "s.sock"), *extra,
    ]  # fmt: skip


def test_install_needs_the_bridge_agent_unless_the_bridge_is_left_out(tmp_path, monkeypatch):
    log = plant_systemctl(tmp_path, monkeypatch)
    out = cli("service", "install", *_args(tmp_path), "--apply")
    assert out.returncode == 1
    assert "--bridge-agent" in out.stderr
    assert not (tmp_path / "units").exists()
    out = cli("service", "install", *_args(tmp_path, "--without-bridge"), "--apply")
    assert out.returncode == 0, out.stderr
    assert [p.name for p in (tmp_path / "units").iterdir()] == ["culture-chat-server-thor.service"]
    assert "--user enable culture-chat-bridge-thor.service" not in calls(log)
    log.unlink()
    with listening(tmp_path / "s.sock"):
        out = cli("service", "start", *_args(tmp_path, "--settle", "0"), "--apply")
    assert out.returncode == 0, out.stderr
    assert not any("bridge" in line for line in calls(log))  # only what is installed


def test_install_warns_about_a_missing_bridge_env_and_refuses_an_open_one(tmp_path, monkeypatch):
    log = plant_systemctl(tmp_path, monkeypatch)
    args = _args(tmp_path, "--bridge-agent", "thor-bridge")
    out = cli("service", "install", *args)
    assert out.returncode == 0
    assert "bridge.env" in out.stderr
    assert "missing" in out.stderr
    (tmp_path / "st").mkdir(mode=0o700)
    env = tmp_path / "st" / "bridge.env"
    env.write_text("CULTURE_CHAT_CREDENTIAL=x\n")
    env.chmod(0o644)
    out = cli("service", "install", *args, "--apply")
    assert out.returncode == 1
    assert "0644" in out.stderr
    assert not (tmp_path / "units").exists()
    assert calls(log) == []
    env.chmod(0o600)
    assert "bridge.env" not in cli("service", "install", *args).stderr


def test_install_refuses_a_bridge_env_that_is_a_link(tmp_path, monkeypatch):
    plant_systemctl(tmp_path, monkeypatch)
    (tmp_path / "st").mkdir(mode=0o700)
    real = tmp_path / "real.env"
    real.write_text("CULTURE_CHAT_CREDENTIAL=x\n")
    real.chmod(0o600)
    (tmp_path / "st" / "bridge.env").symlink_to(real)
    out = cli("service", "install", *_args(tmp_path, "--bridge-agent", "thor-bridge"))
    assert out.returncode == 1
    assert "link" in out.stderr


def test_replacing_a_unit_whose_content_differs_says_so(tmp_path, monkeypatch):
    plant_systemctl(tmp_path, monkeypatch)
    args = _args(tmp_path, "--bridge-agent", "thor-bridge")
    assert cli("service", "install", *args, "--apply").returncode == 0
    server = tmp_path / "units" / "culture-chat-server-thor.service"
    server.write_text("[Unit]\nDescription=edited by hand\n")
    for apply in ([], ["--apply"]):
        steps = json.loads(cli("service", "install", *args, *apply, "--json").stdout)["steps"]
        assert f"replace {server} (its content differs)" in steps
    steps = json.loads(cli("service", "install", *args, "--json").stdout)["steps"]
    assert f"write {server} (unchanged)" in steps


def test_uninstall_stops_only_the_units_that_exist(tmp_path, monkeypatch):
    log = plant_systemctl(tmp_path, monkeypatch)
    args = _args(tmp_path, "--without-bridge")
    assert cli("service", "install", *args, "--apply").returncode == 0
    log.unlink()
    assert cli("service", "uninstall", *_args(tmp_path), "--apply").returncode == 0
    assert calls(log) == [
        "--user stop culture-chat-server-thor.service",
        "--user disable culture-chat-server-thor.service",
        "--user daemon-reload",
    ]


def test_a_unit_that_is_not_active_after_start_fails_the_start(tmp_path, monkeypatch):
    plant_systemctl(tmp_path, monkeypatch)
    args = _args(tmp_path, "--bridge-agent", "thor-bridge")
    assert cli("service", "install", *args, "--apply").returncode == 0
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "is-active culture-chat-bridge")
    out = cli("service", "start", *_args(tmp_path, "--settle", "0"), "--apply")
    assert out.returncode == 2
    assert "not active" in out.stderr
    steps = json.loads(cli("service", "start", *_args(tmp_path), "--json").stdout)["steps"]
    assert any(step.startswith("wait 3s, then systemctl --user is-active") for step in steps)


def test_units_active_but_no_node_socket_fail_the_start(tmp_path, monkeypatch):
    plant_systemctl(tmp_path, monkeypatch)
    args = _args(tmp_path, "--bridge-agent", "thor-bridge")
    assert cli("service", "install", *args, "--apply").returncode == 0
    out = cli("service", "start", *_args(tmp_path, "--settle", "0"), "--apply")
    assert out.returncode == 2
    sock = tmp_path / "s.sock"
    assert f"the node's socket {sock} does not accept a connection 0s after start" in out.stderr
    assert "hint:" in out.stderr


def test_the_dry_run_of_start_shows_the_socket_check_after_is_active(tmp_path, monkeypatch):
    plant_systemctl(tmp_path, monkeypatch)
    assert (
        cli(
            "service", "install", *_args(tmp_path, "--bridge-agent", "thor-bridge"), "--apply"
        ).returncode
        == 0
    )
    steps = json.loads(cli("service", "start", *_args(tmp_path), "--json").stdout)["steps"]
    sock = tmp_path / "s.sock"
    assert steps[-2].startswith("wait 3s, then systemctl --user is-active")
    assert steps[-1] == f"connect to {sock}: the node's socket must accept a connection"
