"""``culture-chat embed`` as a process: it starts, embeds, stops on SIGTERM, and says why it cannot.

The database is the test's own as the embed role; the gateway is a stand-in on loopback.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from culture_chat.server.accounts import Accounts
from tests.db_roles_support import EMBED_ROLE, login_as
from tests.embed_support import stand_in
from tests.server_support import _read_line, connect, running_node, short_dir

EMBED = "thor-embed"
#: A model name other than the default, as an operator may configure it.
OTHER = "Qwen/Qwen3-Embedding-0.6B"


def _env(node, dsn: str | None, key: str | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CULTURE_CHAT_")}
    env.update(
        CULTURE_CHAT_SOCKET=str(node.socket),
        CULTURE_CHAT_STATE_DIR=str(node.state),
        CULTURE_CHAT_AGENT=EMBED,
        CULTURE_CHAT_CREDENTIAL=node.secrets[EMBED],
    )
    if dsn is not None:
        env["CULTURE_CHAT_PG_DSN"] = dsn
    if key is not None:
        env["CULTURE_CHAT_GATEWAY_KEY"] = key
    return env


def _cli(*args: str, env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "culture_chat", "embed", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def test_the_program_embeds_the_named_room_and_stops_on_sigterm(pg_admin_dsn, pg_dsn, pg_conn):
    with (
        running_node(agents=("thor-alice", EMBED)) as node,
        stand_in() as fake,
        login_as(pg_admin_dsn, pg_dsn, EMBED_ROLE) as dsn,
        connect(node, "thor-alice") as alice,
        short_dir() as base,
    ):
        room = alice.create_room("named")
        alice.join(room)
        posted = alice.post(room, "a quiet secret")
        Accounts(node.state / "accounts.json").set_embed(EMBED, [room])
        conf = base / "embed.json"
        conf.write_text(
            json.dumps({"gateway": fake.url, "interval_s": 1, "model": OTHER, "prompt_name": None})
        )
        proc = _cli(
            "--config", str(conf), "--json", env=_env(node, dsn, "k-" + os.urandom(8).hex())
        )
        try:
            ready = json.loads(_read_line(proc, 20.0))
            deadline = time.monotonic() + 20
            stored = None
            while time.monotonic() < deadline and stored is None:
                stored = pg_conn.execute(
                    "SELECT model FROM vectors WHERE message_id = %s", (posted,)
                ).fetchone()
                time.sleep(0.1)
        finally:
            proc.send_signal(signal.SIGTERM)
            _out, err = proc.communicate(timeout=20)
    assert ready == {"embedding": True, "gateway": fake.url.removeprefix("http://"), "model": OTHER}
    assert proc.returncode == 0
    assert fake.counts.embeddings == 1
    assert stored == (OTHER,)  # written under the configured model's name
    assert [(b["model"], "prompt_name" in b) for b in fake.counts.bodies] == [(OTHER, False)]
    assert b"secret" not in err


@pytest.mark.parametrize(
    "missing, code",
    [("config", 1), ("key", 2), ("dsn", 2), ("database", 2)],
)
def test_it_says_why_it_cannot_start(missing: str, code: int) -> None:
    with running_node(agents=("thor-alice", EMBED)) as node, short_dir() as base:
        conf = base / "embed.json"
        if missing != "config":
            conf.write_text(json.dumps({"gateway": "http://127.0.0.1:9"}))
        dsn = None if missing == "dsn" else "host=127.0.0.1 port=9 dbname=none user=none"
        key = None if missing == "key" else "k-" + os.urandom(8).hex()
        done = _cli("--config", str(conf), "--json", env=_env(node, dsn, key))
        _out, err = done.communicate(timeout=30)
    assert done.returncode == code
    assert json.loads(err)["code"] == code


def test_a_key_the_header_cannot_hold_is_refused_at_start_and_never_shown() -> None:
    key = "k-" + os.urandom(8).hex() + "\x01" + os.urandom(4).hex()
    with running_node(agents=("thor-alice", EMBED)) as node, short_dir() as base:
        conf = base / "embed.json"
        conf.write_text(json.dumps({"gateway": "://".join(("http", "127.0.0.1:9"))}))
        done = _cli("--config", str(conf), "--json", env=_env(node, "dbname=none", key))
        _out, err = done.communicate(timeout=30)
    assert done.returncode == 1
    assert key.split("\x01")[0].encode() not in err
    assert "not usable" in json.loads(err)["message"]


def test_sigterm_during_a_request_stops_the_program_at_once(pg_admin_dsn, pg_dsn, pg_conn):
    with (
        running_node(agents=("thor-alice", EMBED)) as node,
        stand_in() as fake,
        login_as(pg_admin_dsn, pg_dsn, EMBED_ROLE) as dsn,
        connect(node, "thor-alice") as alice,
        short_dir() as base,
    ):
        room = alice.create_room("named")
        alice.join(room)
        alice.post(room, "a slow one")
        Accounts(node.state / "accounts.json").set_embed(EMBED, [room])
        fake.delay = 25.0  # the gateway holds the request
        conf = base / "embed.json"
        conf.write_text(json.dumps({"gateway": fake.url, "interval_s": 1}))
        proc = _cli("--config", str(conf), env=_env(node, dsn, "k-" + os.urandom(8).hex()))
        try:
            _read_line(proc, 20.0)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and fake.counts.in_flight == 0:
                time.sleep(0.05)
            in_flight = fake.counts.in_flight
        finally:
            began = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            proc.communicate(timeout=20)
            took = time.monotonic() - began
    assert in_flight == 1
    assert proc.returncode == 0
    assert took < 3.0
