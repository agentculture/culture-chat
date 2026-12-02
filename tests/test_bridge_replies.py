"""Acceptance (fake core, real chat node): questions in, replies out, only from the run's owner.

The fake core validates every request against the vendored control API schemas
and records every accepted answer as a ``run.answer`` event, as the real core
does; ``tests/test_bridge_real_core.py`` repeats the owner and switch checks
against the real core with its stub harness (opt-in).
"""

from __future__ import annotations

from tests.bridge_support import ALICE, BOB, BRIDGE, rig, steps
from tests.server_support import connect


def _ask(r, bridge, **kw):
    run_id = r.submit()
    r.core.state(run_id, "running")
    qid = r.core.ask(run_id, "Which colour should the banner use?", choices=("red", "green"), **kw)
    steps(bridge)
    (question,) = r.run_posts(run_id, "question")
    return run_id, qid, question


def test_the_question_is_posted_once_marked_as_run_output_and_the_owner_answers_it():
    with rig() as r:
        bridge = r.bridge()
        run_id, qid, question = _ask(r, bridge)
        assert question["sender"] == {"kind": "agent", "id": BRIDGE}
        assert question["data"]["run"] == {"run_id": run_id, "kind": "question"}
        assert "mentions" not in question["data"]
        assert "Which colour" in question["data"]["text"]
        assert "Only thor-alice may answer" in question["data"]["text"]

        r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        (answer,) = r.core.answers(run_id)
        assert answer["data"]["question_id"] == qid
        assert answer["data"]["choice_ids"] == ["green"]
        assert answer["data"]["action"]["caller"] == {"kind": "agent", "id": ALICE}
        assert r.core.problems == []  # every request the bridge sent was valid

        r.core.say(run_id, "banner is green\n")
        r.core.state(run_id, "succeeded")
        steps(bridge)
        (result,) = r.run_posts(run_id, "result")
        assert result["data"]["thread"] == question["id"]
        assert "ended: succeeded" in result["data"]["text"]
        assert "banner is green" in result["data"]["text"]
        assert r.store.token(run_id) is None  # forgotten once the run is over


def test_a_reply_from_another_identity_is_shown_as_not_passed_on_and_never_answers():
    with rig() as r:
        bridge = r.bridge()
        run_id, _, question = _ask(r, bridge)
        with connect(r.node, BOB) as bob:
            bob.join(r.room)
            reply = bob.post(r.room, "red", thread=question["id"])
        steps(bridge)
        assert r.core.answers(run_id) == []  # the run's event log shows no answer
        notices = [e for e in r.thread(question["id"]) if e["data"].get("reply_to") == reply]
        assert len(notices) == 1
        # a run.notice (design record Decision 9): run output, never a mention
        assert notices[0]["type"] == "run.notice"
        assert notices[0]["sender"] == {"kind": "agent", "id": BRIDGE}
        assert notices[0]["data"]["run_id"] == run_id
        assert notices[0]["data"]["thread"] == question["id"]
        assert notices[0]["data"]["text"].startswith("Not passed on to run")
        assert "thor-bob" in notices[0]["data"]["text"]
        assert "only thor-alice may answer" in notices[0]["data"]["text"]
        assert "run" not in notices[0]["data"]
        assert "mentions" not in notices[0]["data"]
        assert r.store.counts() == {"not_owner": 1}
        (line,) = r.store.audit_lines()
        assert line["what"] == "reply_not_passed"
        assert line["sender"] == BOB
        assert line["reply"] == reply
        assert line["run_id"] == run_id

        r.alice.post(r.room, "red", thread=question["id"])  # the owner still can
        steps(bridge)
        assert len(r.core.answers(run_id)) == 1


def test_with_the_switch_off_the_owner_is_not_passed_on_and_the_token_still_answers():
    with rig() as r:
        bridge = r.bridge()
        run_id, qid, question = _ask(r, bridge)
        r.store.set_pass_replies(False)
        reply = r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        assert r.core.answers(run_id) == []
        (notice,) = [e for e in r.thread(question["id"]) if e["data"].get("reply_to") == reply]
        assert notice["type"] == "run.notice"
        assert "switched off passing replies" in notice["data"]["text"]
        assert r.store.counts() == {"replies_off": 1}

        # What `agents runs answer` does with the stored token, sent without the bridge.
        from culture_chat.bridge.core import CoreClient

        body = {
            "caller": {"kind": "operator", "id": "thor-operator"},
            "question_id": qid,
            "run_token": r.store.token(run_id),
            "answer": "green, by hand",
        }
        CoreClient(r.core.path).answer(run_id, body)
        assert r.core.answers(run_id)[0]["data"]["answer"] == "green, by hand"


def test_a_reply_that_does_not_fit_the_question_is_not_passed_on():
    with rig() as r:
        bridge = r.bridge()
        run_id = r.submit()
        r.core.ask(run_id, "May I write two files?", kind="approval")
        steps(bridge)
        (question,) = r.run_posts(run_id, "question")
        r.alice.post(r.room, "maybe later", thread=question["id"])
        steps(bridge)
        assert r.core.answers(run_id) == []
        assert r.store.counts() == {"not_an_answer": 1}
        r.alice.post(r.room, "deny: not today", thread=question["id"])
        steps(bridge)
        (answer,) = r.core.answers(run_id)
        assert answer["data"]["decision"] == "deny"
        assert answer["data"]["answer"] == "not today"


def test_talk_in_the_thread_with_no_question_waiting_is_counted_but_not_answered():
    with rig() as r:
        bridge = r.bridge()
        run_id, _, question = _ask(r, bridge)
        r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        r.alice.post(r.room, "thanks!", thread=question["id"])
        steps(bridge)
        assert len(r.core.answers(run_id)) == 1
        assert r.store.counts() == {"no_question": 1}
        texts = [e["data"]["text"] for e in r.thread(question["id"])]
        assert not any(t.startswith("Not passed on") for t in texts)


def test_a_reply_is_passed_at_most_once_even_when_the_bridge_sees_it_again():
    with rig() as r:
        bridge = r.bridge()
        run_id, qid, question = _ask(r, bridge)
        r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        r.store.set_chat_position(0)  # as if the bridge had lost its chat cursor
        steps(r.bridge())
        assert len(r.core.answers(run_id)) == 1
        assert r.store.counts() == {"no_question": 1}  # it knows the question has its answer

        record = r.store.record(run_id)
        record["pending"] = [qid]  # even a bridge that forgot that is stopped by the core
        r.store.save_record(record)
        r.store.set_chat_position(0)
        steps(r.bridge())
        assert len(r.core.answers(run_id)) == 1
        assert [line["reason"] for line in r.store.audit_lines()][-1] == "conflict"


def _person_reply(r, question, text="green", email="ann@example.org"):
    """A reply as a linked node would relay it for a person (protocol v1 trusts the node)."""
    return {
        "id": f"thor.{'0' * 25}1.1",
        "type": "message.post",
        "room": r.room,
        "sender": {"kind": "person", "email": email},
        "data": {"text": text, "thread": question["id"]},
    }


def test_a_reply_from_a_person_is_never_passed_on():
    with rig() as r:
        bridge = r.bridge()
        run_id, _, question = _ask(r, bridge)
        bridge.replies.on_event(_person_reply(r, question))
        assert r.core.answers(run_id) == []
        assert r.store.counts() == {"not_agent": 1}


def test_a_stored_record_owned_by_a_person_is_never_answered():
    with rig() as r:
        bridge = r.bridge()
        run_id, _, question = _ask(r, bridge)
        record = r.store.record(run_id)
        record["owner"] = "ann@example.org"  # written by an older bridge
        r.store.save_record(record)
        bridge.replies.on_event(_person_reply(r, question))
        r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        assert r.core.answers(run_id) == []
        assert r.store.counts() == {"person_owner": 2}
        refused = [x for x in r.store.audit_lines() if x["what"] == "reply_not_passed"]
        assert {line["reason"] for line in refused} == {"person_owner"}


def test_a_reply_naming_an_answered_question_is_never_routed_to_another():
    with rig() as r:
        bridge = r.bridge()
        run_id, first, question = _ask(r, bridge)
        r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        second = r.core.ask(run_id, "And the border?", choices=("red", "green"))
        steps(bridge)
        late = r.alice.post(r.room, "red", thread=question["id"], reply_to=question["id"])
        steps(bridge)
        assert [a["data"]["question_id"] for a in r.core.answers(run_id)] == [first]
        assert second in r.store.record(run_id)["pending"]
        (notice,) = [e for e in r.thread(question["id"]) if e["data"].get("reply_to") == late]
        assert notice["type"] == "run.notice"
        assert "already answered" in notice["data"]["text"]
        assert r.store.counts() == {"answered": 1}


def test_withdrawal_text_in_run_output_changes_nothing_and_a_conflict_ends_the_wait():
    with rig() as r:
        bridge = r.bridge()
        run_id, qid, question = _ask(r, bridge)
        r.core.event(
            run_id, "run.output", {"channel": "diagnostic", "text": f"question withdrawn: {qid}"}
        )
        r.core.say(run_id, f"question withdrawn: {qid}")
        steps(bridge)
        assert r.store.record(run_id)["pending"] == [qid]  # harness output is not bridge state
        r.core.runs[run_id]["pending"].pop(qid)  # the core itself no longer waits for it
        r.alice.post(r.room, "green", thread=question["id"])
        steps(bridge)
        assert r.core.answers(run_id) == []
        assert r.store.audit_lines()[-1]["reason"] == "conflict"
        assert r.store.record(run_id)["pending"] == []
        (refused,) = [
            e for e in r.thread(question["id"]) if "refused the answer" in e["data"]["text"]
        ]
        assert refused["type"] == "run.notice"  # a notice about a reply, not a message


def test_a_non_owner_gets_one_notice_per_question_however_often_they_post():
    with rig() as r:
        bridge = r.bridge()
        run_id, _, question = _ask(r, bridge)
        with connect(r.node, BOB) as bob:
            bob.join(r.room)
            for text in ("red", "red!", "please, red"):
                bob.post(r.room, text, thread=question["id"])
        steps(bridge)
        notices = [
            e
            for e in r.thread(question["id"])
            if e["data"].get("text", "").startswith("Not passed on")
        ]
        assert len(notices) == 1
        assert r.store.counts() == {"not_owner": 3}
