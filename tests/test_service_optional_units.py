"""The web, embed and compact units: off by default, secrets only from 0600 files."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from culture_chat.service import envfiles, units
from culture_chat.service.envfiles import EnvFileError, check_env_file
from culture_chat.service.redact import describe_failure, redact
from tests.service_support import calls, cli, listening, plant_systemctl

PASSWORD = "-".join(("made", "up", "sentinel"))
KEY = "-".join(("made", "up", "gateway", "value"))
#: A stand-in database address, built from parts (no credential-shaped literal in the file).
DSN = "".join(("postgresql", "://", "chat", ":", PASSWORD, "@", "db.example.invalid", ":5432/chat"))


def _args(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--node", "thor", "--unit-dir", str(tmp_path / "units"), "--root", str(tmp_path / "root"),
        "--state-dir", str(tmp_path / "st"), "--socket", str(tmp_path / "s.sock"),
        *extra,
    ]  # fmt: skip


def _inst(tmp_path: Path, *extra: str) -> list[str]:
    return ["install", *_args(tmp_path, "--bridge-agent", "thor-bridge", *extra)]


def _secrets(tmp_path: Path) -> None:
    state = tmp_path / "st"
    state.mkdir(exist_ok=True)
    state.chmod(0o700)
    (state / "db.env").write_text(f"CULTURE_CHAT_PG_DSN={DSN}\n")  # what the node reads
    (state / "gateway.env").write_text(f"CULTURE_CHAT_GATEWAY_KEY={KEY}\n")
    (state / "web.env").write_text(f"CULTURE_CHAT_AGENT=thor-web\nCULTURE_CHAT_CREDENTIAL={KEY}\n")
    (state / "embed.env").write_text(
        f"CULTURE_CHAT_AGENT=thor-embed\nCULTURE_CHAT_CREDENTIAL={KEY}\n"
    )
    (state / "compact.env").write_text(
        f"CULTURE_CHAT_AGENT=thor-compact\nCULTURE_CHAT_CREDENTIAL={KEY}\n"
    )
    for name in ("db.env", "gateway.env", "web.env", "embed.env", "compact.env"):
        (state / name).chmod(0o600)


def test_the_default_install_has_only_the_two_units(tmp_path, monkeypatch) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    out = cli("service", *_inst(tmp_path), "--apply")
    assert out.returncode == 0, out.stderr
    assert sorted(p.name for p in (tmp_path / "units").iterdir()) == [
        "culture-chat-bridge-thor.service",
        "culture-chat-server-thor.service",
    ]
    assert not any(k in line for line in calls(log) for k in ("web", "embed", "compact"))
    server = (tmp_path / "units" / "culture-chat-server-thor.service").read_text()
    assert "EnvironmentFile" not in server  # no database unless asked
    status = json.loads(cli("service", "status", *_args(tmp_path), "--json").stdout)
    assert sorted(status["units"]) == [
        "culture-chat-bridge-thor.service",
        "culture-chat-server-thor.service",
    ]


def test_each_optional_unit_is_installed_only_when_asked(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    flags = ["--with-web", "--with-embed", "--with-compact", "--database"]
    for flag in flags:
        out = cli("service", *_inst(tmp_path), flag, "--apply")
        assert out.returncode == 0, out.stderr
    names = sorted(p.name for p in (tmp_path / "units").iterdir())
    assert names == [
        "culture-chat-bridge-thor.service",
        "culture-chat-compact-thor.service",
        "culture-chat-embed-thor.service",
        "culture-chat-server-thor.service",
        "culture-chat-web-thor.service",
    ]


def test_units_name_secret_files_and_hold_no_password(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    flags = ["--with-web", "--with-embed", "--with-compact", "--database"]
    assert cli("service", *_inst(tmp_path), *flags, "--apply").returncode == 0
    state = tmp_path / "st"
    texts = {p.name: p.read_text() for p in (tmp_path / "units").iterdir()}
    assert len(texts) == 5
    for name, text in texts.items():  # a test reads every generated unit
        for secret in (PASSWORD, KEY, DSN, "postgres", "://", "password"):
            assert secret.lower() not in text.lower(), (name, secret)
    server, web = texts["culture-chat-server-thor.service"], texts["culture-chat-web-thor.service"]
    embed = texts["culture-chat-embed-thor.service"]
    compact = texts["culture-chat-compact-thor.service"]
    assert f"EnvironmentFile={state}/db.env\n" in server  # the node's role: it migrates
    # The web and embed programs connect as their own roles (migration 0005), so each names
    # its own file and never the node's db.env.
    assert f"EnvironmentFile={state}/web.env\n" in web  # the web account, secret and role
    assert "web.env" not in server + embed + compact
    assert f"EnvironmentFile={state}/embed.env\n" in embed  # the embed account and role
    assert "embed.env" not in server + web + compact
    assert f"EnvironmentFile={state}/gateway.env\n" in embed
    assert f"EnvironmentFile={state}/gateway.env\n" in compact
    assert f"EnvironmentFile={state}/compact.env\n" in compact  # the compactor account only
    assert "compact.env" not in server + web + embed
    assert "db.env" not in web + embed + compact
    assert "gateway.env" not in web
    for text in (web, embed, compact):
        assert "Requires=" not in text
        assert "After=culture-chat-server-thor.service" in text
        assert "Restart=on-failure" in text


def test_the_web_unit_listens_on_a_unix_socket_never_a_port(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    out = cli("service", *_inst(tmp_path), "--with-web", "--apply")
    assert out.returncode == 0, out.stderr
    text = (tmp_path / "units" / "culture-chat-web-thor.service").read_text()
    exec_line = next(x for x in text.splitlines() if x.startswith("ExecStart="))
    assert exec_line.endswith(f"culture-chat web --listen-unix {tmp_path}/st/web.sock")
    assert not re.search(r"(:\d{2,5}\b|--port|0\.0\.0\.0|--listen\s)", exec_line)
    custom = tmp_path / "w" / "web.sock"
    out = cli("service", *_inst(tmp_path), "--with-web", "--web-socket", str(custom))
    assert f"--listen-unix {custom}" not in out.stdout  # dry run lists steps, not content
    assert out.returncode == 0


@pytest.mark.parametrize("mode", [0o640, 0o644, 0o660, 0o700, 0o666])
def test_install_refuses_an_env_file_wider_than_0600(tmp_path, monkeypatch, mode) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    (tmp_path / "st" / "web.env").chmod(mode)
    out = cli("service", *_inst(tmp_path), "--with-web", "--apply")
    assert out.returncode != 0
    assert "web.env" in out.stderr
    assert f"{mode:04o}" in out.stderr
    for secret in (PASSWORD, DSN, "postgresql"):
        assert secret not in out.stderr + out.stdout
    assert not (tmp_path / "units").exists()
    assert calls(log) == []


def test_a_narrower_env_file_passes_and_a_missing_one_only_warns(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    out = cli("service", *_inst(tmp_path), "--with-embed")
    assert out.returncode == 0
    assert "embed.env" in out.stderr
    assert "gateway.env" in out.stderr
    assert "missing" in out.stderr
    _secrets(tmp_path)
    (tmp_path / "st" / "embed.env").chmod(0o400)
    out = cli("service", *_inst(tmp_path), "--with-embed")
    assert out.returncode == 0
    assert "embed.env" not in out.stderr


def test_the_mode_check_never_returns_or_prints_content(tmp_path) -> None:
    path = tmp_path / "x.env"
    path.write_text(f"A={PASSWORD}\n")
    path.chmod(0o644)
    with pytest.raises(EnvFileError) as err:
        check_env_file(path)
    assert PASSWORD not in str(err.value)
    link = tmp_path / "link.env"
    link.symlink_to(path)
    with pytest.raises(EnvFileError):
        check_env_file(link)
    assert check_env_file(tmp_path / "none.env") is False


def test_an_env_file_of_another_user_or_in_a_directory_others_write_is_refused(
    tmp_path, monkeypatch
) -> None:
    path = tmp_path / "x.env"
    path.write_text("A=b\n")
    path.chmod(0o600)
    assert check_env_file(path) is True
    tmp_path.chmod(0o777)
    with pytest.raises(EnvFileError) as err:
        check_env_file(path)
    assert "0777" in str(err.value)
    tmp_path.chmod(0o700)
    real = envfiles.os.getuid()
    monkeypatch.setattr(envfiles.os, "getuid", lambda: real + 1)
    with pytest.raises(EnvFileError) as err:
        check_env_file(path)
    assert "another user" in str(err.value)


@pytest.mark.parametrize("mode", [0o750, 0o755, 0o701])
def test_install_with_web_refuses_a_state_directory_wider_than_0700(
    tmp_path, monkeypatch, mode
) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    (tmp_path / "st").chmod(mode)
    out = cli("service", *_inst(tmp_path), "--with-web", "--apply")
    assert out.returncode == 1
    assert f"{mode:04o}" in out.stderr
    assert "0700" in out.stderr
    assert not (tmp_path / "units").exists()
    assert calls(log) == []
    # without the web unit the same directory is fine
    assert cli("service", *_inst(tmp_path), "--with-embed").returncode == 0


def test_install_with_web_checks_the_named_socket_directory(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    custom = tmp_path / "w"
    custom.mkdir(mode=0o755)
    custom.chmod(0o755)
    args = ("--with-web", "--web-socket", str(custom / "web.sock"))
    out = cli("service", *_inst(tmp_path), *args)
    assert out.returncode == 1
    assert str(custom) in out.stderr
    custom.chmod(0o700)
    assert cli("service", *_inst(tmp_path), *args).returncode == 0


def test_start_stop_order_and_uninstall_cover_the_optional_units(tmp_path, monkeypatch) -> None:
    log = plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    extra = ["--with-web", "--with-embed", "--with-compact"]
    assert cli("service", *_inst(tmp_path), *extra, "--apply").returncode == 0
    log.unlink()
    with listening(tmp_path / "s.sock"):
        out = cli("service", "start", *_args(tmp_path), "--settle", "0", "--apply")
    assert out.returncode == 0, out.stderr
    starts = [x.split()[-1] for x in calls(log) if x.startswith("--user start ")]
    assert starts == [
        f"culture-chat-{k}-thor.service" for k in ("server", "bridge", "web", "embed", "compact")
    ]
    log.unlink()
    assert cli("service", "stop", *_args(tmp_path), "--apply").returncode == 0
    stops = [x.split()[-1] for x in calls(log) if x.startswith("--user stop ")]
    assert stops == list(reversed(starts))
    status = json.loads(cli("service", "status", *_args(tmp_path), "--json").stdout)
    assert len(status["units"]) == 5
    assert cli("service", "uninstall", *_args(tmp_path), "--apply").returncode == 0
    assert list((tmp_path / "units").iterdir()) == []


def test_a_path_systemd_would_misread_is_refused_for_optional_units() -> None:
    with pytest.raises(units.UnitError):
        units.render_optional("web", "thor", Path("/o"), Path("/s t"), Path("/s"), (), Path("/w"))
    with pytest.raises(units.UnitError):
        units.render_optional("web", "thor", Path("/o"), Path("/st"), Path("/s"), ())
    with pytest.raises(units.UnitError):
        units.render_optional("tcp", "thor", Path("/o"), Path("/st"), Path("/s"), ())


@pytest.mark.parametrize(
    "text",
    [
        f"connection to server failed: {DSN}",
        f"could not connect: host=db user=chat password={PASSWORD} dbname=chat",
        f"FATAL: password authentication failed for 'chat' password: '{PASSWORD}'",
        f"bad address chat:{PASSWORD}@db.example.invalid",
        f'dsn="postgres://chat:{PASSWORD}@h/x?sslmode=require"',
    ],
)
def test_a_failed_connection_is_described_without_password_or_connection_string(text) -> None:
    message = describe_failure(OSError(text), secrets=[PASSWORD])
    assert PASSWORD not in message
    assert "postgres" not in message.lower().replace("<connection string redacted>", "")
    assert "://" not in message
    assert message.startswith("OSError")


def test_a_known_secret_is_removed_in_any_shape() -> None:
    assert PASSWORD not in redact(f"odd {PASSWORD}!! wrapper", [PASSWORD])
    assert redact("plain failure: connection refused") == "plain failure: connection refused"
    assert describe_failure(RuntimeError("")) == "RuntimeError"


def test_a_failing_apply_reports_no_secret(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "daemon-reload")
    _secrets(tmp_path)
    out = cli("service", *_inst(tmp_path), "--with-web", "--apply")
    assert out.returncode == 2
    assert PASSWORD not in out.stderr + out.stdout
