"""``bridge submit``: a replayed submit, person owners, and a run the bridge could not save."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from culture_chat.bridge.core import CoreClient
from culture_chat.bridge.submit import SubmitError, UnsavedRun, submit
from tests.bridge_support import ALICE, BRIDGE, rig


def _submit(r, store=None, **kw):
    return submit(
        CoreClient(r.core.path, timeout=5),
        store or r.store,
        owner=kw.pop("owner", ALICE),
        agent_id="thor-worker",
        harness="stub",
        repo="/srv/repo",
        task="t",
        room=r.room,
        **kw,
    )


def test_a_replay_keeps_the_token_already_stored():
    with rig() as r:
        first = _submit(r, idempotency_key="chat-submit-same")
        run_id = first["run"]["id"]
        held = r.store.token(run_id)
        record = r.store.record(run_id)
        again = _submit(r, idempotency_key="chat-submit-same")
        assert again["run"]["id"] == run_id
        assert again["replayed"] is True
        assert again["token_held"] is True
        assert r.store.token(run_id) == held  # a replay carries no token; the stored one stays
        assert r.store.record(run_id) == record
        assert len(r.core.runs) == 1


def test_a_replay_with_no_token_stored_says_the_replies_cannot_be_served():
    with rig() as r:
        r.core.drop_submit_answers = 1  # the core takes the submit, its answer is lost
        sent = _submit(r)
        run_id = sent["run"]["id"]
        assert sent["replayed"] is True
        assert sent["token_held"] is False
        assert r.store.token(run_id) is None
        assert r.store.record(run_id)["run_id"] == run_id  # questions and result still post
        assert len(r.core.runs) == 1  # one run, taken once


def test_the_cli_says_plainly_when_a_replay_leaves_no_token():
    with rig() as r:
        r.core.drop_submit_answers = 1
        out = _cli(r, "--json")
        assert out.returncode == 0, out.stderr
        shown = json.loads(out.stdout)
        assert shown["token_held"] is False
        assert "cannot serve this run's replies" in shown["warning"]
        assert "cannot serve this run's replies" in out.stderr
        assert f"agents runs cancel {shown['run_id']} --without-token" in out.stderr


def test_a_person_owner_is_refused_before_anything_is_sent():
    with rig() as r:
        with pytest.raises(SubmitError, match=r"person sign-in.*\(planned\)"):
            _submit(r, owner="ann@example.org")
        assert not any(req[0] == "POST" for req in r.core.requests)
        out = _cli(r, owner="ann@example.org")
        assert out.returncode == 1
        assert "person sign-in" in out.stderr


def test_a_run_the_bridge_could_not_save_is_named_with_how_to_stop_it():
    with rig() as r:
        blocked = r.base / "tokens-file"
        blocked.write_text("not a directory")
        from culture_chat.bridge.store import BridgeStore

        store = BridgeStore(r.base / "bridge", blocked)
        with pytest.raises(UnsavedRun) as err:
            _submit(r, store=store)
        (run_id,) = r.core.runs
        assert err.value.run_id == run_id
        assert err.value.token_saved is False
        out = _cli(r, token_dir=str(blocked))
        assert out.returncode == 2
        assert "the core accepted run" in out.stderr
        assert "--without-token" in out.stderr


def test_a_run_whose_record_could_not_be_saved_is_stopped_with_its_stored_token():
    with rig() as r:
        state = r.base / "state-file"
        state.write_text("not a directory")
        out = _cli(r, state_dir=str(state))
        assert out.returncode == 2
        run_id = next(iter(r.core.runs))
        assert f"the core accepted run {run_id}" in out.stderr
        assert f"agents runs cancel {run_id}" in out.stderr


def _cli(r, *extra: str, owner: str = ALICE, token_dir=None, state_dir=None):
    env = r.node.env(BRIDGE)
    env.update(
        CULTURE_AGENTS_SOCKET=str(r.core.path),
        CULTURE_CHAT_BRIDGE_TOKEN_DIR=token_dir or str(r.base / "tokens"),
    )
    args = ["--state-dir", state_dir or str(r.base / "bridge"), "--for", owner, "--room", r.room]
    args += ["--agent", "thor-worker", "--harness", "stub", "--repo", "/srv/repo", "--task", "t"]
    return subprocess.run(
        [sys.executable, "-m", "culture_chat", "bridge", "submit", *args, *extra],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
