"""``culture-chat service``: the units, the dry-run default and the systemctl calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from culture_chat.service import units
from tests.service_support import calls, cli, plant_systemctl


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
    text = units.render_bridge("thor", Path("/opt/cc"), Path("/st"), Path("/run/cc/node.sock"))
    assert "After=culture-chat-server-thor.service" in text
    assert "Wants=culture-chat-server-thor.service" in text
    assert "Requires=" not in text  # the bridge must not take the server down with it
    assert "ExecStart=/opt/cc/current/bin/culture-chat bridge run" in text
    assert "Restart=on-failure" in text
    assert "WantedBy=default.target" in text
    assert "Environment=CULTURE_CHAT_SOCKET=/run/cc/node.sock" in text
    assert "EnvironmentFile=-/st/bridge.env" in text


@pytest.mark.parametrize("bad", ["a b", "a%b", 'a"b', "a$b", "a\nb"])
def test_a_path_systemd_would_reinterpret_is_refused(bad: str) -> None:
    exe, state, secrets = Path("/opt") / bad, Path("/st"), Path("/s")
    with pytest.raises(units.UnitError):
        units.render_server("thor", exe, state, secrets)


def test_dry_run_is_the_default_and_changes_nothing(tmp_path: Path, monkeypatch) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    unit_dir = tmp_path / "units"
    root = tmp_path / "root"
    out = cli(
        "service", "install", "--node", "thor", "--unit-dir", str(unit_dir),
        "--root", str(root), "--state-dir", str(tmp_path / "st"),
        "--socket", str(tmp_path / "s.sock"), "--json",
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
        "--socket", str(tmp_path / "s.sock"), "--apply", "--json",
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
    state.mkdir()
    (state / "node.db").write_text("rooms")
    common = ["--node", "thor", "--unit-dir", str(unit_dir), "--state-dir", str(state)]
    common += ["--root", str(tmp_path / "root")]
    assert cli("service", "install", *common, "--apply").returncode == 0
    log.unlink()
    assert cli("service", "start", *common, "--apply").returncode == 0
    assert calls(log) == [
        "--user start culture-chat-server-thor.service",
        "--user start culture-chat-bridge-thor.service",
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
