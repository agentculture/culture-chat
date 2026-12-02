"""culture-chat 0.12.3 as released stores the two new types and does not deliver them (t6).

The link protocol stays 1 (design record Decision 1): a node of 0.12 judges an event of a
type it does not know by its envelope, stores it and forwards it, and sends it to no client.
This runs the released code's own link check, store and delivery filter (built from the
release commit, ``tests/release_support.py``) on events signed by this build.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tests.release_support import released_wheel
from tests.test_federation_new_types import RUN_ID, SCOPE, Origin, agent

SCRIPT = """
import json, sys
from pathlib import Path
from culture_chat import __version__
from culture_chat.federation import checks
from culture_chat.server import delivery
from culture_chat.server.keys import NodeKey
from culture_chat.store import Store

given = json.load(sys.stdin)
folder = Path(given["folder"])

class Trust:
    def key_of(self, node):
        return given["keys"].get(node)

store = Store(folder / "old.db", "thor")
own = NodeKey.load_or_create(folder / "old.key")
out = []
for ev in given["events"]:
    try:
        checks.check(ev, store, Trust(), "thor", own)
        code = None
        store.append(ev)
    except checks.Refused as refused:
        code = refused.code
    out.append({"id": ev["id"], "type": ev["type"], "refused": code})
sub = delivery.Subscription(store, {"kind": "agent", "id": "odin-owner"}, None)
for row, ev in zip(out, given["events"]):
    row["held"] = store.get(ev["id"]) is not None
    row["delivered"] = sub.wants(ev)
print(json.dumps({"version": __version__, "rows": out}))
"""


@pytest.fixture(scope="module")
def released(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("released-0.12.3-types")
    wheel = released_wheel(base)
    unpacked = base / "unpacked"
    with zipfile.ZipFile(wheel) as zipped:
        zipped.extractall(unpacked)
    return unpacked


def _events(folder: Path) -> tuple[list[dict], dict[str, str]]:
    odin = Origin("odin", folder)
    owner = agent("odin-owner")
    create = odin.event("room.create", owner, {"name": "work", "scope": SCOPE})
    room = create["id"]
    joins = [odin.event("member.join", agent(w), {}, room) for w in ("odin-owner", "odin-bridge")]
    post = odin.event("message.post", owner, {"text": "root"}, room)
    notice = {"text": "not passed on", "thread": post["id"], "reply_to": post["id"]}
    notice["run_id"] = RUN_ID
    compaction = {"first": post["id"], "last": post["id"], "model": "m", "text": "gist"}
    events = [create, *joins, post]
    events.append(odin.event("run.notice", agent("odin-bridge"), notice, room))
    events.append(odin.event("room.compaction", agent("odin-bridge"), compaction, room))
    return events, {"odin": odin.key.public_b64}


def test_0_12_3_stores_the_new_types_and_delivers_them_to_no_client(released, tmp_path) -> None:
    events, keys = _events(tmp_path)
    script = tmp_path / "judge.py"
    script.write_text(SCRIPT, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "CULTURE_CHAT_PG_DSN"}
    env["PYTHONPATH"] = str(released)  # ahead of this checkout's editable install
    done = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps({"folder": str(tmp_path), "keys": keys, "events": events}),
        cwd=released,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    assert answer["version"] == "0.12.3"
    rows = {row["type"]: row for row in answer["rows"]}
    for etype in ("run.notice", "room.compaction"):
        assert rows[etype]["refused"] is None, rows[etype]
        assert rows[etype]["held"] is True
        assert rows[etype]["delivered"] is False
    assert rows["message.post"]["delivered"] is True  # the filter itself works
