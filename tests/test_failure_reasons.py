"""A state file and ``status --json`` hold a fixed reason for a database failure, never libpq's
text (review finding): no host name, address, role name or email, for each failure shape. The
full, redacted text stays in the log."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from culture_chat.db import DatabaseError, SchemaError
from culture_chat.embed.main import Embedder, Settings
from culture_chat.observe import files, report
from culture_chat.server.accounts import Accounts
from culture_chat.service import failures
from tests.embed_support import stand_in
from tests.person_support import person_node
from tests.server_support import connect, running_node, short_dir

HOST = "db-" + "x7q2" + ".invalid"
ADDRESS = ".".join(("192", "0", "2", "10"))
ROLE = "chat" + "_role_" + "k9"
EMAIL = "ann" + "@" + "example.org"
WHERE = f'connection to server at "{ADDRESS}" ({HOST}), port 5432 failed'
SHAPES = [
    (f"could not connect to the chat database: failed to resolve host '{HOST}'", "DatabaseError",
     failures.RESOLVE),
    (f"the chat database failed: {WHERE}: Connection refused", "DatabaseError", failures.REFUSED),
    (f'the chat database failed: {WHERE}: FATAL:  password authentication failed for user "{ROLE}"',
     "DatabaseError", failures.AUTH),
    (f'the chat database failed: {WHERE}: FATAL:  role "{ROLE}" does not exist', "DatabaseError",
     failures.AUTH),
    (f"the chat database failed: {WHERE}: timeout expired", "DatabaseError", failures.TIMEOUT),
    (f"the schema of {ROLE} at {HOST} is newer than this build ({EMAIL})", "SchemaError",
     failures.SCHEMA),
    (f"the chat database failed: {EMAIL} at {ADDRESS} as {ROLE}", "DatabaseError", failures.OTHER),
]  # fmt: skip
SECRETS = (HOST, ADDRESS, ROLE, EMAIL)


def _clean(text: str, *more: str) -> None:
    for word in (*SECRETS, *more):
        assert word not in text, word


@pytest.mark.parametrize(("text", "kind", "reason"), SHAPES)
def test_each_failure_shape_is_a_fixed_reason_and_a_class_name(text, kind, reason) -> None:
    said = failures.state_reason(text, kind)
    assert said == f"the chat database: {reason} ({kind})"
    assert failures.is_state_reason(said)
    _clean(said)


@pytest.mark.parametrize(("text", "kind", "reason"), SHAPES)
def test_the_reader_reduces_a_file_written_with_libpq_text(tmp_path, text, kind, reason) -> None:
    files.write(tmp_path, files.NODE_FILE, {"failing": text, "last_ok_at": time.time()})
    found = report.collect(tmp_path)
    assert found["postgres"]["why"].startswith(f"the chat database: {reason} (")
    _clean(json.dumps(found))
    _clean("\n".join(report.lines(found)))


@pytest.mark.parametrize(("text", "kind", "reason"), SHAPES[:5])
def test_the_reader_reduces_an_embed_file_with_the_databases_text(tmp_path, text, kind, reason):
    files.write(tmp_path, files.EMBED_FILE, {"failing": text})
    found = report.collect(tmp_path)
    assert found["embed"]["failing"].startswith(f"the chat database: {reason} (")
    _clean(json.dumps(found))


def test_the_full_text_goes_to_the_log_once(tmp_path) -> None:
    lines: list[str] = []
    err = DatabaseError(SHAPES[0][0])
    said = [failures.logged_reason(err, lines.append) for _ in range(3)]
    assert lines == [SHAPES[0][0]]
    assert said[0] == "the chat database: cannot resolve the host (DatabaseError)"
    assert failures.logged_reason(SchemaError("x"), lines.append).endswith("(SchemaError)")


# -- a real node and a real embed program ---------------------------------------------------


def _status(state: Path) -> str:
    env = dict(os.environ, CULTURE_CHAT_STATE_DIR=str(state))
    args = ["service", "status", "--node", "thor", "--state-dir", str(state)]
    args += ["--unit-dir", str(state / "units"), "--root", str(state / "rel"), "--allow-dev-root"]
    done = subprocess.run(
        [sys.executable, "-m", "culture_chat", *args, "--json"],
        capture_output=True, text=True, env=env, timeout=30, check=True,
    )  # fmt: skip
    return done.stdout


def _failing_file(state: Path) -> str:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        doc = files.read(state, files.NODE_FILE)
        if doc and doc.get("failing"):
            return json.dumps(doc)
        time.sleep(0.2)
    raise AssertionError("the node never reported a failed read")


def _refused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]  # closed again: nothing listens there


def _dsns(pg_dsn: str) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Failing addresses built from the test database's, with what each must not show."""
    info = conninfo_to_dict(pg_dsn)
    role = "nosuch_" + os.urandom(3).hex()
    port = str(_refused_port())
    host = "db-" + os.urandom(3).hex() + ".invalid"
    return {
        "resolve": (make_conninfo(pg_dsn, host=host), (host,)),
        "refused": (make_conninfo(pg_dsn, host="127.0.0.1", port=port), ("127.0.0.1", port)),
        "role": (make_conninfo(pg_dsn, user=role), (role, str(info.get("host") or ""))),
    }


@pytest.mark.parametrize("shape", ["resolve", "refused", "role"])
def test_the_node_writes_no_host_address_or_role(pg_dsn, shape) -> None:
    dsn, hidden = _dsns(pg_dsn)[shape]
    hidden = tuple(word for word in hidden if word)
    with person_node(dsn) as node:
        written = _failing_file(node.state)
        shown = _status(node.state)
    for text in (written, shown):
        assert "the chat database: " in text
        _clean(text, *hidden)


@pytest.mark.parametrize("shape", ["refused", "role"])
def test_the_embed_program_writes_no_address_or_role(pg_dsn, shape) -> None:
    dsn, hidden = _dsns(pg_dsn)[shape]
    lines: list[str] = []
    with (
        running_node(agents=("thor-alice", "thor-embed")) as node,
        stand_in() as fake,
        short_dir() as base,
    ):
        with connect(node, "thor-alice") as alice:
            room = alice.create_room("named")
            alice.join(room)
            alice.post(room, "one message to embed")
        Accounts(node.state / "accounts.json").set_embed("thor-embed", [room])
        settings = Settings(
            node_socket=node.socket,
            account="thor-embed",
            credential=node.secrets["thor-embed"],
            dsn=dsn,
            key="k-" + os.urandom(8).hex(),
            gateway=fake.server.server_address[:2],
            state=base,
        )
        with Embedder(settings, log=lines.append) as embedder:
            embedder.reporter = files.Reporter(base, files.EMBED_FILE)
            assert embedder.step() == "failed"
        written = (base / files.EMBED_FILE).read_text()
    assert '"failing": "the chat database: ' in written
    _clean(written, *hidden)
    assert (
        "the chat database: "
        + ("connection refused" if shape == "refused" else "authentication refused")
        in written
    )
    assert any(line.startswith("could not connect to the chat database") for line in lines)
