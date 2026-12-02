"""``service upgrade`` and ``rollback`` rewrite a unit whose text the release renders differently.

A web unit installed by 0.13.0 names ``db.env`` and ``web.env``; this build's names ``web.env``
alone. ``upgrade`` says so in the dry run, rewrites it with ``--apply`` (recording the old text),
and stops before changing anything when a unit it would rewrite names an env file that is
missing. ``rollback`` restores the recorded text. The releases are stand-ins (a script per
build) and ``systemctl`` is the recording fake the service tests use.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from culture_chat.cli._service_install import OPTIONAL_ENV
from culture_chat.service import units
from tests.server_support import short_dir
from tests.service_support import calls, cli, listening, plant_systemctl

WEB = "culture-chat-web-thor.service"
EMBED = "culture-chat-embed-thor.service"
OLD, NEW = "0.13.0", "0.14.0"
#: The secret files of 0.13.0's optional units (``_service_install.OPTIONAL_ENV`` at 0.13.0).
OLD_ENV = {"web": ("db.env", "web.env"), "embed": ("db.env", "gateway.env")}


def _release(root: Path, label: str) -> None:
    binary = root / "releases" / label / "venv" / "bin" / "culture-chat"
    binary.parent.mkdir(parents=True)
    binary.write_text(f"#!/bin/sh\necho culture-chat {label}\n")
    binary.chmod(0o755)


def _args(base: Path) -> list[str]:
    return [
        "--node", "thor", "--unit-dir", str(base / "units"), "--root", str(base / "root"),
        "--state-dir", str(base / "st"), "--socket", str(base / "s.sock"),
    ]  # fmt: skip


def _old_unit(base: Path, kind: str) -> str:
    files = tuple(base / "st" / name for name in OLD_ENV[kind])
    web = base / "st" / "web.sock" if kind == "web" else None
    root, state, sock = base / "root", base / "st", base / "s.sock"
    return units.render_optional(kind, "thor", root, state, sock, files, web)


def _setup(base: Path, monkeypatch, env_files=("db.env", "web.env", "gateway.env", "embed.env")):
    """Release 0.13.0 is current with its web and embed units installed; 0.14.0 is built."""
    log = plant_systemctl(base, monkeypatch)
    state = base / "st"
    state.mkdir(mode=0o700)
    for name in env_files:
        (state / name).write_text("NAME=stand-in\n")
        (state / name).chmod(0o600)
    for label in (OLD, NEW):
        _release(base / "root", label)
    (base / "root" / "current").symlink_to(Path("releases") / OLD / "venv")
    (base / "units").mkdir()
    for kind, name in (("web", WEB), ("embed", EMBED)):
        (base / "units" / name).write_text(_old_unit(base, kind))
    return log


def _upgrade(base: Path, *extra: str):
    wheel = base / f"culture_chat-{NEW}-py3-none-any.whl"
    return cli("service", "upgrade", *_args(base), "--wheel", str(wheel), "--settle", "0", *extra)


def _current_web(base: Path) -> str:
    files = tuple(base / "st" / name for name in OPTIONAL_ENV["web"])
    root, state, sock = base / "root", base / "st", base / "s.sock"
    return units.render_optional("web", "thor", root, state, sock, files, base / "st" / "web.sock")


def test_the_dry_run_names_the_rewrite_and_changes_nothing(monkeypatch) -> None:
    with short_dir() as base:
        _setup(base, monkeypatch)
        done = _upgrade(base, "--json")
        assert done.returncode == 0, done.stderr
        steps = json.loads(done.stdout)["steps"]
        web = next(s for s in steps if s.startswith(f"rewrite {base / 'units' / WEB}"))
        assert f"-EnvironmentFile={base / 'st' / 'db.env'}" in web
        assert "systemctl --user daemon-reload" in steps
        assert steps.index(web) < next(i for i, s in enumerate(steps) if s.startswith("point "))
        assert "culture_chat_web" in done.stderr  # the role the web program must read
        assert "refuses at start" in done.stderr
        assert (base / "units" / WEB).read_text() == _old_unit(base, "web")


def test_apply_rewrites_the_units_records_the_old_text_and_reloads(monkeypatch) -> None:
    with short_dir() as base:
        log = _setup(base, monkeypatch)
        with listening(base / "s.sock"):
            done = _upgrade(base, "--apply")
        assert done.returncode == 0, done.stderr
        assert (base / "units" / WEB).read_text() == _current_web(base)
        assert "db.env" not in (base / "units" / WEB).read_text()
        kept = base / "root" / "releases" / OLD / "units" / WEB
        assert kept.read_text() == _old_unit(base, "web")
        log_lines = calls(log)
        reload_at = log_lines.index("--user daemon-reload")
        assert reload_at < log_lines.index(f"--user start {WEB}")


def test_a_missing_env_file_stops_the_upgrade_before_any_change(monkeypatch) -> None:
    with short_dir() as base:
        log = _setup(base, monkeypatch, env_files=("db.env", "web.env", "gateway.env"))
        done = _upgrade(base, "--apply")
        assert done.returncode == 1
        assert "embed.env" in done.stderr
        assert "CULTURE_CHAT_AGENT=..., CULTURE_CHAT_CREDENTIAL=..., CULTURE_CHAT_PG_DSN=..." in (
            done.stderr
        )
        assert "stand-in" not in done.stderr  # names of variables only, never a value
        assert (base / "units" / EMBED).read_text() == _old_unit(base, "embed")
        assert (base / "root" / "current").resolve().parent.name == OLD
        assert calls(log) == []


def test_rollback_restores_the_recorded_unit_text(monkeypatch) -> None:
    with short_dir() as base:
        _setup(base, monkeypatch)
        with listening(base / "s.sock"):
            assert _upgrade(base, "--apply").returncode == 0
            back = cli("service", "rollback", *_args(base), "--settle", "0", "--apply")
        assert back.returncode == 0, back.stderr
        assert (base / "units" / WEB).read_text() == _old_unit(base, "web")
        assert (base / "root" / "current").resolve().parent.name == OLD


def test_a_failed_start_puts_the_old_unit_text_back(monkeypatch) -> None:
    with short_dir() as base:
        _setup(base, monkeypatch)
        monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", f"is-active {WEB}")
        with listening(base / "s.sock"):
            done = _upgrade(base, "--apply")
        assert done.returncode == 2
        assert (base / "units" / WEB).read_text() == _old_unit(base, "web")
        assert (base / "root" / "current").resolve().parent.name == OLD


@pytest.mark.parametrize("verb", ["upgrade", "rollback"])
def test_units_that_already_match_are_not_rewritten(monkeypatch, verb) -> None:
    with short_dir() as base:
        _setup(base, monkeypatch)
        (base / "units" / WEB).write_text(_current_web(base))
        (base / "units" / EMBED).unlink()
        if verb == "upgrade":
            done = _upgrade(base, "--json")
        else:
            (base / "root" / "previous").symlink_to(Path("releases") / NEW / "venv")
            done = cli("service", "rollback", *_args(base), "--json")
        assert done.returncode == 0, done.stderr
        assert not [s for s in json.loads(done.stdout)["steps"] if s.startswith("rewrite ")]
