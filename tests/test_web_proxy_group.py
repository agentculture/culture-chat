"""A proxy that is another user reaches the web socket through one named group, and only so.

What a test can show without a second user: with ``--proxy-group`` the socket is 0660 of that
group in a directory of the program's user that gives the group read and enter and others
nothing; a directory that is missing, group-writable, open to others or of another group stops
the start; without the option nothing changes. The group here is the test user's own, so that a
member of the group who is another user connects, and one outside it is refused, is the kernel's
file-mode check and is not exercised.
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from culture_chat.cli import _service_upgrade
from culture_chat.service import units
from tests.server_support import short_dir
from tests.service_support import cli, plant_systemctl
from tests.test_service_optional_units import _inst, _secrets
from tests.web_support import exchange, web_command, web_env

GID = os.getgid()
NODE_SOCKET = Path("/nonexistent/node.sock")


def _command(listen: Path, conf: Path, group: str) -> list[str]:
    conf.write_text("{}")
    return [*web_command(listen, conf, NODE_SOCKET), "--proxy-group", group]


def _start(listen: Path, conf: Path, group: str = str(GID)) -> subprocess.CompletedProcess:
    return subprocess.run(
        _command(listen, conf, group), env=web_env(None, None), capture_output=True, text=True
    )


def _shared(base: Path, mode: int = 0o2750) -> Path:
    os.chmod(base, 0o700)
    made = base / "shared"
    made.mkdir()
    os.chmod(made, mode)
    return made


def test_the_socket_is_0660_of_the_group_in_a_2750_directory() -> None:
    with short_dir() as base:
        listen = _shared(base) / "web.sock"
        proc = subprocess.Popen(
            _command(listen, base / "web.json", str(GID)),
            env=web_env(None, None),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            assert json.loads(proc.stdout.readline())["listen"] == str(listen)
            info = listen.lstat()
            assert stat.S_IMODE(info.st_mode) == 0o660
            assert info.st_gid == GID
            assert exchange(listen, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n").status == 200
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()


@pytest.mark.parametrize("mode", [0o770, 0o751, 0o755, 0o2775])
def test_a_directory_the_group_writes_or_others_enter_stops_the_start(mode: int) -> None:
    with short_dir() as base:
        made = _shared(base, mode)
        done = _start(made / "web.sock", base / "web.json")
        assert done.returncode == 2, done.stderr
        assert f"{mode & 0o777:04o}" in done.stderr
        assert not (made / "web.sock").exists()


def test_a_missing_directory_is_not_made_for_a_group() -> None:
    with short_dir() as base:
        os.chmod(base, 0o700)
        done = _start(base / "absent" / "web.sock", base / "web.json")
        assert done.returncode == 2, done.stderr
        assert "made beforehand" in done.stderr
        assert not (base / "absent").exists()


def test_a_directory_of_another_group_stops_the_start() -> None:
    others = [g for g in os.getgroups() if g != GID]
    if not others:
        pytest.skip("the test user is in one group only")
    with short_dir() as base:
        made = _shared(base)
        done = _start(made / "web.sock", base / "web.json", str(others[0]))
        assert done.returncode == 2, done.stderr
        assert "not the proxy group" in done.stderr


def test_an_unknown_group_is_a_user_error() -> None:
    with short_dir() as base:
        done = _start(_shared(base) / "web.sock", base / "web.json", "no-such-group-here")
        assert done.returncode == 1, done.stderr
        assert "no-such-group-here" in done.stderr


def test_the_unit_carries_the_group_and_upgrade_keeps_it(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    shared = tmp_path / "w"
    shared.mkdir()
    shared.chmod(0o2750)
    args = ("--with-web", "--web-socket", str(shared / "web.sock"), "--web-proxy-group", str(GID))
    out = cli("service", *_inst(tmp_path), *args, "--apply")
    assert out.returncode == 0, out.stderr
    text = (tmp_path / "units" / "culture-chat-web-thor.service").read_text()
    line = next(x for x in text.splitlines() if x.startswith("ExecStart="))
    assert line.endswith(f"--listen-unix {shared}/web.sock --proxy-group {GID}")
    assert _service_upgrade._render("web", "thor", text) == text


def test_install_checks_the_shared_directory_first(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    shared = tmp_path / "w"
    shared.mkdir()
    shared.chmod(0o755)
    args = ("--with-web", "--web-socket", str(shared / "web.sock"), "--web-proxy-group", str(GID))
    out = cli("service", *_inst(tmp_path), *args)
    assert out.returncode == 1
    assert str(shared) in out.stderr


@pytest.mark.parametrize("name", ["a b", "x;y", "$(id)", "-lead", ""])
def test_a_group_name_systemd_could_misread_is_refused(name: str) -> None:
    root, state = Path("/r"), Path("/s")
    with pytest.raises(units.UnitError):
        units.render_optional("web", "thor", root, state, state / "n", (), state / "w", name)


def test_the_linger_hint_is_printed_only_when_linger_is_off(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    marks = tmp_path / "linger"
    marks.mkdir()
    monkeypatch.setenv("CULTURE_CHAT_LINGER_DIR", str(marks))
    off = cli("service", *_inst(tmp_path))
    assert "enable-linger" in off.stderr
    (marks / pwd.getpwuid(os.getuid()).pw_name).touch()
    on = cli("service", *_inst(tmp_path))
    assert "enable-linger" not in on.stderr


def test_install_without_listen_keeps_the_installed_link_address(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    first = cli("service", *_inst(tmp_path), "--listen", "127.0.0.1:7740", "--apply")
    assert first.returncode == 0, first.stderr
    unit = tmp_path / "units" / "culture-chat-server-thor.service"
    before = unit.read_text()
    assert "--listen 127.0.0.1:7740" in before
    again = cli("service", *_inst(tmp_path), "--with-web", "--apply")
    assert again.returncode == 0, again.stderr
    assert unit.read_text() == before
    assert "keeping the installed link address" in again.stderr
    changed = cli("service", *_inst(tmp_path), "--listen", "127.0.0.1:7741", "--apply")
    assert changed.returncode == 0, changed.stderr
    assert "--listen 127.0.0.1:7741" in unit.read_text()


@pytest.mark.parametrize("mode", [0o700, 0o710, 0o740])
def test_a_directory_the_group_cannot_read_and_enter_stops_the_start(mode: int) -> None:
    with short_dir() as base:
        made = _shared(base, mode)
        done = _start(made / "web.sock", base / "web.json")
        assert done.returncode == 2, done.stderr
        assert f"{mode:04o}" in done.stderr


def test_a_directory_with_an_access_control_list_stops_the_start() -> None:
    """A list could give a user outside the group the socket while the mode still reads 2750."""
    setfacl = shutil.which("setfacl")
    if setfacl is None:
        pytest.skip("no setfacl on this machine")
    with short_dir() as base:
        made = _shared(base)
        for spec in (f"d:u:{os.getuid()}:rw", f"u:{os.getuid()}:rx"):
            done = subprocess.run([setfacl, "-m", spec, str(made)], capture_output=True)
            if done.returncode != 0:
                pytest.skip("this filesystem takes no access control list")
            os.chmod(made, 0o2750)
            refused = _start(made / "web.sock", base / "web.json")
            assert refused.returncode == 2, refused.stderr
            assert "access control list" in refused.stderr
            assert not (made / "web.sock").exists()
            subprocess.run([setfacl, "-b", str(made)], check=True)


@pytest.mark.parametrize("name", ["\u00b2", "\u0661\u0662", ""])
def test_a_group_that_is_not_a_plain_number_or_a_name_is_a_user_error(name: str) -> None:
    with short_dir() as base:
        done = _start(_shared(base) / "web.sock", base / "web.json", name)
        assert done.returncode == 1, done.stderr
        assert "no group named" in done.stderr


def test_the_proxy_group_needs_the_web_unit(tmp_path, monkeypatch) -> None:
    plant_systemctl(tmp_path, monkeypatch)
    _secrets(tmp_path)
    out = cli("service", *_inst(tmp_path), "--web-proxy-group", str(GID))
    assert out.returncode == 1
    assert "--with-web" in out.stderr
