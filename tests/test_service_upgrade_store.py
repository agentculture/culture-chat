"""A roll back to the released 0.12.3 starts on a store a newer build has added to.

The choice (docs/service.md, "The store across an upgrade and a roll back"): a newer build only
adds to the store, the schema version stays 1, and 0.12 ignores what it does not know. The
older build here is the released 0.12.3, built from its commit; the newer one is this checkout.
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

import pytest

from culture_chat.client import Client
from culture_chat.server.accounts import Accounts
from tests.release_support import add_what_a_newer_build_adds, released_wheel
from tests.server_support import short_dir, stop_node
from tests.service_support import (
    build_wheel,
    cli,
    lend_dependencies,
    listening,
    plant_systemctl,
    run_node,
)

BRIDGE = ["--bridge-agent", "thor-bridge"]


@pytest.fixture(scope="module")
def wheels(tmp_path_factory):
    base = tmp_path_factory.mktemp("released")
    return released_wheel(base), build_wheel(base, "0.13.0")


def _version(root: Path) -> str:
    out = subprocess.run(
        [str(root / "current" / "bin" / "culture-chat"), "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.split()[-1]


def test_a_roll_back_to_0_12_3_starts_on_a_store_a_newer_build_added_to(wheels, monkeypatch):
    old, new = wheels
    with short_dir() as base:
        plant_systemctl(base, monkeypatch)
        secret = Accounts(base / "state" / "accounts.json").add("thor-alice")
        root, sock, state = base / "root", base / "run" / "node.sock", base / "state"
        args = [
            "--node", "thor", "--unit-dir", str(base / "units"), "--root", str(root),
            "--state-dir", str(state), "--socket", str(sock),
        ]  # fmt: skip

        def step(*verb: str) -> None:
            extra = [] if verb[0] == "rollback" else ["--installer-arg=--no-deps"]
            extra += BRIDGE if verb[0] == "install" else ["--settle", "0"]
            with listening(sock):
                out = cli("service", *verb, *args, *extra, "--apply")
            assert out.returncode == 0, out.stderr
            lend_dependencies(root)

        def node(text: str | None, room: str | None) -> tuple[str, list[str]]:
            proc = run_node(root / "current" / "bin" / "culture-chat", "thor", sock, state)
            try:
                with Client.connect("thor-alice", secret, socket_path=sock) as c:
                    rid = room or c.create_room("general")
                    c.join(rid)
                    if text:
                        c.post(rid, text)
                    got = [e["data"].get("text") for e in c.history(rid) if "text" in e["data"]]
                    return rid, got
            finally:
                stop_node(proc)

        step("install", "--wheel", str(old))
        assert _version(root) == "0.12.3"
        room, _ = node("written by 0.12.3", None)

        step("upgrade", "--wheel", str(new))
        assert _version(root) == "0.13.0"
        _, texts = node("written by the newer build", room)
        assert texts == ["written by 0.12.3", "written by the newer build"]
        add_what_a_newer_build_adds(state / "node.db")

        step("rollback")
        assert _version(root) == "0.12.3"
        _, texts = node("written after the roll back", room)
        # the rooms and every message, including the ones written after the upgrade, remain
        assert texts == [
            "written by 0.12.3",
            "written by the newer build",
            "written after the roll back",
        ]
        # the additions are still there, untouched, and a rebuild by 0.12.3 skips the new type
        rebuild = (
            "import sys; from culture_chat.store.store import Store; "
            "s = Store(sys.argv[1], 'thor'); s.rebuild_projections(); s.close()"
        )
        python = root / "current" / "bin" / "python"
        done = subprocess.run(
            [str(python), "-c", rebuild, str(state / "node.db")], capture_output=True, text=True
        )
        assert done.returncode == 0, done.stderr
        conn = sqlite3.connect(state / "node.db")
        try:
            held = {r[0] for r in conn.execute("SELECT type FROM log")}
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
            version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        finally:
            conn.close()
        assert {"run.notice", "room.compaction"} <= held
        assert {"link_rewind", "scope_held", "scope_held_since"} <= tables
        assert version == ("1",)
