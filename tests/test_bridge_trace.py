"""The run's trace context on what the bridge posts: read from the core, never derived."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from culture_chat.bridge import trace
from tests.bridge_support import rig, steps

BRIDGE_PACKAGE = Path(__file__).resolve().parent.parent / "culture_chat" / "bridge"


def _derived(run_id: str) -> str:
    return hashlib.sha256(f"trace:{run_id}".encode()).hexdigest()[:32]


def _parts(event: dict) -> tuple[str, str, str, str]:
    version, trace_id, span, flags = event["trace"]["traceparent"].split("-")
    return trace_id, span, flags, version


def test_a_post_is_a_child_of_the_runs_root_span_with_the_flags_the_core_gave():
    with rig() as r:
        bridge = r.bridge()
        run_id = r.submit()
        r.core.ask(run_id, "Which?")
        r.core.state(run_id, "failed", "the harness stopped")
        steps(bridge)
        shown = r.core.traceparent(run_id)
        _, run_trace, root, flags = shown.split("-")
        assert run_trace != _derived(run_id)  # the fake's ids are random, the bridge reads them
        posts = r.run_posts(run_id)
        assert [e["data"]["run"]["kind"] for e in posts] == ["question", "result"]
        spans = set()
        for event in posts:
            trace_id, span, got_flags, version = _parts(event)
            assert (version, trace_id, got_flags) == ("00", run_trace, flags)
            assert span not in (root, "0" * 16)
            spans.add(span)
        assert len(spans) == 2  # one span id per run event
        found = trace.find_posts(r.history(), run_trace)
        assert [e["id"] for e in found] == [e["id"] for e in posts]


def test_the_sampled_flag_is_the_one_the_core_gives_when_the_post_is_made():
    with rig() as r:
        bridge = r.bridge()
        run_id = r.submit()
        r.core.flags = "00"  # the core stopped exporting after the submit
        r.core.ask(run_id, "Which?")
        steps(bridge)
        assert _parts(r.run_posts(run_id, "question")[0])[2] == "00"
        r.core.flags = "01"
        r.core.state(run_id, "succeeded")
        steps(bridge)
        assert _parts(r.run_posts(run_id, "result")[0])[2] == "01"


def test_a_notice_about_a_reply_is_in_the_runs_trace_too():
    with rig() as r:
        bridge = r.bridge()
        run_id = r.submit()
        r.core.ask(run_id, "Which?")
        steps(bridge)
        r.store.set_pass_replies(False)
        question = r.run_posts(run_id, "question")[0]
        reply = r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        notice = [e for e in r.history() if e["data"].get("reply_to") == reply]
        assert len(notice) == 1
        assert notice[0]["type"] == "run.notice"
        assert _parts(notice[0])[0] == r.core.traceparent(run_id).split("-")[1]


def test_a_run_without_trace_context_is_posted_without_it_and_the_audit_says_so():
    with rig() as r:
        bridge = r.bridge()
        run_id = r.submit()
        r.core.flags = None  # a response that lacks the trace
        r.store.save_record({**r.store.record(run_id), "trace": None})
        r.core.ask(run_id, "Which?")
        r.core.state(run_id, "failed")
        steps(bridge)
        posts = r.run_posts(run_id)
        assert len(posts) == 2
        assert all("trace" not in e for e in posts)
        lines = [x for x in r.store.audit_lines() if x["what"] == "posted_without_trace"]
        assert len(lines) == 1
        assert lines[0]["run_id"] == run_id  # once per run


def test_a_record_from_an_older_bridge_has_no_trace_and_none_is_invented():
    with rig() as r:
        run_id = r.submit()
        record = r.store.record(run_id)
        record.pop("trace", None)
        r.store.save_record(record)
        r.core.flags = None
        bridge = r.bridge()
        r.core.say(run_id, "hi")
        r.core.state(run_id, "succeeded")
        steps(bridge)
        assert "trace" not in r.run_posts(run_id, "result")[0]


def test_the_trace_of_a_record_is_kept_when_the_core_cannot_be_read():
    with rig() as r:
        bridge = r.bridge()
        run_id = r.submit()
        stored = r.store.record(run_id)["trace"]["traceparent"]
        assert stored == r.core.traceparent(run_id)
        r.core.ask(run_id, "Which?")
        original = bridge.core.run

        def down(*_a, **_k):
            from culture_chat.bridge.core import CoreError

            raise CoreError("unavailable", "down")

        bridge.core.run = down
        post = bridge.trace_for(r.store.record(run_id), "1")
        bridge.core.run = original
        assert post["traceparent"].split("-")[1] == stored.split("-")[1]


def test_no_module_of_the_bridge_computes_a_trace_id_from_a_run_id():
    """The old rule was sha256("trace:" + run_id); nothing under the bridge may compute it."""
    for path in sorted(BRIDGE_PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            texts = []
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                texts.append(node.value)
            for text in texts:
                assert not text.startswith("trace:"), f"{path.name}: {text!r}"
            if isinstance(node, ast.FunctionDef):
                assert node.name not in ("trace_id_of", "context_for"), f"{path.name}: {node.name}"
    assert not hasattr(trace, "trace_id_of")
    assert not hasattr(trace, "context_for")


def test_a_traceparent_with_a_trailing_newline_is_not_used():
    from culture_chat.bridge import trace as trace_mod

    good = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    assert trace_mod.parse(good) is not None
    assert trace_mod.parse(good + "\n") is None
    assert trace_mod.child(good + "\n", "k") is None
