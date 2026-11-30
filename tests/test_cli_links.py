"""``culture-chat links``: this node's trust entry, the trust list, the peers it dials, refusals."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from tests.federation_rogue import Rogue, RogueLink
from tests.federation_support import eventually, mesh
from tests.server_support import short_dir


def _cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", *args],
        capture_output=True,
        text=True,
        env=dict(os.environ),
        timeout=60,
    )


def test_cert_trust_and_peers_verbs_edit_the_local_files() -> None:
    with short_dir() as d:
        a, b = str(d / "a"), str(d / "b")
        got = _cli("links", "cert", "--node", "thor", "--state-dir", a, "--json")
        assert got.returncode == 0, got.stderr
        entry = json.loads(got.stdout)
        assert entry["node"] == "thor"
        assert entry["cert"]
        assert len(entry["fingerprint"]) == 64
        again = json.loads(
            _cli("links", "cert", "--node", "thor", "--state-dir", a, "--json").stdout
        )
        assert again == entry  # the same key gives the same entry

        added = _cli("links", "admit", "thor", entry["cert"], "--state-dir", b)
        assert added.returncode == 0, added.stderr
        listed = json.loads(_cli("links", "trust", "--state-dir", b, "--json").stdout)
        assert [t["node"] for t in listed] == ["thor"]
        assert listed[0]["fingerprint"] == entry["fingerprint"]
        twice = _cli("links", "admit", "odin", entry["cert"], "--state-dir", b)
        assert twice.returncode == 1
        assert "hint:" in twice.stderr  # one key, two names
        assert _cli("links", "revoke", "thor", "--state-dir", b).returncode == 0
        assert json.loads(_cli("links", "trust", "--state-dir", b, "--json").stdout) == []
        assert _cli("links", "revoke", "thor", "--state-dir", b).returncode == 1

        assert _cli("links", "dial", "thor", "127.0.0.1:7100", "--state-dir", b).returncode == 0
        bad = _cli("links", "dial", "odin", "thor:7100", "--state-dir", b)
        assert bad.returncode == 1
        assert "hint:" in bad.stderr
        peers = json.loads(_cli("links", "peers", "--state-dir", b, "--json").stdout)
        assert peers == [{"node": "thor", "address": "127.0.0.1:7100"}]
        assert _cli("links", "forget", "thor", "--state-dir", b).returncode == 0
        assert json.loads(_cli("links", "peers", "--state-dir", b, "--json").stdout) == []


def test_status_and_refusals_read_what_a_running_node_wrote() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a", "b"), [("a", "b")], extra_trust=[rogue.entry()]) as m:
            state = str(m["a"].state)
            status = json.loads(_cli("links", "status", "--state-dir", state, "--json").stdout)
            assert status["links"]["b"]["caught_up"] is True
            assert status["node"] == "a"
            from culture_chat.federation.certs import trust_entry

            link = RogueLink(rogue, m["a"].port, [trust_entry(m["a"].state / "node.key", "a")])
            try:
                forged = rogue.event(
                    "message.post",
                    {"kind": "agent", "id": "b-agent"},
                    {"text": "x"},
                    origin="b",
                    room="b." + "0" * 26 + ".1",
                )
                assert link.offer(forged)["code"] == "bad_signature"
            finally:
                link.close()
            eventually(lambda: m["a"].refusals())
            got = _cli("links", "refusals", "--state-dir", state, "--json")
            assert got.returncode == 0, got.stderr
            report = json.loads(got.stdout)
            assert report["counts"] == {"bad_signature": 1}
            assert report["lines"][0]["id"] == forged["id"]
            text = _cli("links", "refusals", "--state-dir", state)
            assert "bad_signature 1" in text.stdout


def test_links_without_a_state_dir_holding_a_status_says_so() -> None:
    with short_dir() as d:
        got = _cli("links", "status", "--state-dir", str(d), "--json")
        assert got.returncode == 0
        assert json.loads(got.stdout)["running"] is False
