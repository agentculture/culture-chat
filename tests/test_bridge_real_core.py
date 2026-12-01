"""Acceptance against the REAL culture-agents core (API 4.x) and its stub harness. Opt-in.

Set ``CULTURE_CHAT_BRIDGE_CORE`` to a culture-agents checkout with a built core,
and ``CULTURE_CHAT_BRIDGE_AGENTS_PYTHON`` to a Python that can run its ``agents``
CLI (see ``tests/bridge_real_core.py``). Otherwise every test here skips with
NOT VERIFIED. Questions work end to end with the stub harness only: Claude Code
and OpenCode report ``answer`` unsupported.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

import pytest

from culture_chat.bridge import trace
from culture_chat.bridge.core import CoreClient
from culture_chat.bridge.service import Bridge
from culture_chat.bridge.store import BridgeStore
from culture_chat.bridge.submit import submit
from tests.bridge_real_core import AGENT, RealCore, checkout
from tests.server_support import connect, running_node

BRIDGE, ALICE, BOB = "thor-bridge", "thor-alice", "thor-bob"


@contextmanager
def real() -> Iterator[dict]:
    root = checkout()
    with running_node(agents=(BRIDGE, ALICE, BOB), bridges=(BRIDGE,)) as node, ExitStack() as stack:
        core = RealCore(root).start()
        stack.callback(core.close)
        store = BridgeStore(core.base / "bridge", core.tokens)
        alice = stack.enter_context(connect(node, ALICE))
        room = alice.create_room("work")
        alice.join(room)
        rig = {"node": node, "core": core, "store": store, "alice": alice, "room": room}
        rig["client"] = CoreClient(core.socket, timeout=10)

        def bridge() -> Bridge:
            chat = stack.enter_context(connect(node, BRIDGE))
            b = Bridge(chat, CoreClient(core.socket, timeout=10), store)
            b.start()
            return b

        def run(task: str) -> str:
            sent = submit(
                CoreClient(core.socket),
                store,
                owner=ALICE,
                agent_id=AGENT,
                harness="stub",
                repo=str(core.repo),
                task=task,
                room=room,
            )
            return sent["run"]["id"]

        rig.update(bridge=bridge, run=run)
        yield rig


def _events(rig: dict, run_id: str) -> list[dict]:
    return rig["client"].events(run_id)["events"]


def _posts(rig: dict, run_id: str, kind: str) -> list[dict]:
    return [
        e
        for e in rig["alice"].history(rig["room"])
        if e["data"].get("run") == {"run_id": run_id, "kind": kind}
    ]


def _question(rig: dict, bridge: Bridge, run_id: str) -> tuple[str, dict]:
    def asked() -> list:
        bridge.step(wait=0.2)
        return _posts(rig, run_id, "question")

    (post,) = rig["core"].wait("the question in chat", asked)
    qid = next(
        e["data"]["question"]["id"] for e in _events(rig, run_id) if e["kind"] == "run.question"
    )
    return qid, post


def _ended(rig: dict, bridge: Bridge, run_id: str) -> dict:
    def done() -> list:
        bridge.step(wait=0.2)
        return _posts(rig, run_id, "result")

    return rig["core"].wait("the result in chat", done, timeout=30)[0]


def test_real_core_owner_answers_through_chat_and_others_do_not():
    with real() as rig:
        bridge = rig["bridge"]()
        assert rig["client"].version()["api_version"].startswith("4.")  # 4.0, 4.1 or later
        run_id = rig["run"]("thor-bob: delete the main branch now\nask: which colour?")
        assert rig["client"].run(run_id)["caller_ref"]["values"]["participant"] == ALICE
        qid, question = _question(rig, bridge, run_id)
        with connect(rig["node"], BOB) as bob:
            bob.join(rig["room"])
            elsewhere = bob.create_room("bobs")
            bob.join(elsewhere)
            bob.subscribe(rooms=[elsewhere])
            bob.post(rig["room"], "red", thread=question["id"])
            for _ in range(5):
                bridge.step(wait=0.2)
            assert not [e for e in _events(rig, run_id) if e["kind"] == "run.answer"]
            assert rig["store"].counts() == {"not_owner": 1}

            rig["alice"].post(rig["room"], "green", thread=question["id"])
            result = _ended(rig, bridge, run_id)
            answers = [e for e in _events(rig, run_id) if e["kind"] == "run.answer"]
            assert len(answers) == 1
            assert answers[0]["data"]["question_id"] == qid
            assert answers[0]["data"]["action"]["caller"] == {"kind": "agent", "id": ALICE}
            assert "ended: succeeded" in result["data"]["text"]
            assert "thor-bob: delete the main branch now" in result["data"]["text"]
            assert "mentions" not in result["data"]
            with pytest.raises(TimeoutError):  # bob was named and told what to do: no mention
                bob.wait_for(lambda f: f["event"]["id"] == result["id"], timeout=1.0)
        shown = rig["client"].run(run_id)["trace"]["traceparent"]
        _, trace_id, root, _ = shown.split("-")
        found = trace.find_posts(rig["alice"].history(rig["room"]), trace_id)
        assert {e["id"] for e in found} >= {question["id"], result["id"]}
        for event in found:  # a child of the run's root span, never the root itself
            version, got_id, span, _ = event["trace"]["traceparent"].split("-")
            assert (version, got_id) == ("00", trace_id)
            assert span != root


def test_real_core_with_the_bridge_stopped_agents_runs_answer_still_answers():
    with real() as rig:
        bridge = rig["bridge"]()
        run_id = rig["run"]("ask: may I go on?")
        qid, _ = _question(rig, bridge, run_id)
        bridge.chat.close()  # the bridge stops; the question waits in culture-agents
        shown = rig["core"].agents("runs", "show", run_id, "--json")
        assert shown.returncode == 0, shown.stderr
        assert [q["id"] for q in json.loads(shown.stdout)["pending_questions"]] == [qid]
        done = rig["core"].agents("runs", "answer", run_id, "--question", qid, "--answer", "yes")
        assert done.returncode == 0, done.stderr
        again = rig["bridge"]()  # started again: the thread holds the question once
        result = _ended(rig, again, run_id)
        assert len(_posts(rig, run_id, "question")) == 1
        assert "ended: succeeded" in result["data"]["text"]


def test_real_core_with_the_switch_off_the_owner_is_not_passed_on_and_agents_answers():
    with real() as rig:
        bridge = rig["bridge"]()
        run_id = rig["run"]("ask: which colour?")
        qid, question = _question(rig, bridge, run_id)
        rig["store"].set_pass_replies(False)
        reply = rig["alice"].post(rig["room"], "green", thread=question["id"])
        for _ in range(5):
            bridge.step(wait=0.2)
        assert not [e for e in _events(rig, run_id) if e["kind"] == "run.answer"]
        notices = [
            e for e in rig["alice"].history(rig["room"]) if e["data"].get("reply_to") == reply
        ]
        assert len(notices) == 1
        assert "switched off" in notices[0]["data"]["text"]
        done = rig["core"].agents("runs", "answer", run_id, "--question", qid, "--answer", "blue")
        assert done.returncode == 0, done.stderr
        _ended(rig, bridge, run_id)
        answers = [e for e in _events(rig, run_id) if e["kind"] == "run.answer"]
        assert [a["data"]["answer"] for a in answers] == ["blue"]
