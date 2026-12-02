"""Chat -> run: a reply in a run's thread reaches ``runs answer`` only from the run's owner.

A reply is a ``message.post`` in the thread of a run the bridge serves, from
anyone but the bridge, without ``run``. In order:

1. which run and question it answers: the question it replies to (a question
   that no longer waits is ``answered``; such a reply is never re-routed), else
   the one run in the thread that waits; none waiting is ``no_question``,
   several is ``ambiguous``;
2. the run's owner must be an agent id (a record owned by a person is never
   answered: ``person_owner``), the sender must be an agent (``not_agent``:
   chat protocol v1 lets any trusted linked node speak for a person) and the
   agent recorded for the run at submit (``not_owner``), the off switch must be
   on (``replies_off``), the bridge must hold the run's token (``no_token``),
   and the text must fit the question (``not_an_answer``).

Each reply not passed on is counted and audited, and (except ``no_question``,
which is ordinary talk in a thread) the thread is told why; a sender who is not
the owner is told once per question. A passed reply is sent once: the core
refuses a second answer to a question with ``conflict``, and that ends the
bridge's wait for the question. Chat text is never read for anything but the
answer itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from culture_chat.bridge import posts
from culture_chat.bridge.core import CoreError
from culture_chat.bridge.submit import is_agent_id, principal

if TYPE_CHECKING:
    from culture_chat.bridge.service import Bridge


#: Reasons that concern who sent the reply: the thread is told once per sender and question.
NOT_THE_OWNER = frozenset({"not_owner", "not_agent", "person_owner"})


def _who(participant: dict[str, Any]) -> str:
    return participant.get("id") or participant.get("email") or participant.get("node", "?")


class ReplyHandler:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self.store = bridge.store

    def handle(self, wait: float) -> None:
        frames = self.bridge.chat.drain()
        if not frames:
            try:
                frames = [self.bridge.chat.next_event(wait)]
            except TimeoutError:
                return
        for frame in frames:
            self.on_event(frame["event"])
            self.store.set_chat_position(frame["position"])

    def on_event(self, event: dict[str, Any]) -> None:
        data = event.get("data") or {}
        if event.get("type") != "message.post" or "run" in data or "thread" not in data:
            return
        if event.get("sender") == self.bridge.me:
            return
        served = [
            r
            for r in self.store.records()
            if r.get("room") == event.get("room")
            and r.get("root") == data["thread"]
            and not r.get("skip")
        ]
        if served:
            self.on_reply(event, served)

    def _target(self, event: dict, served: list[dict]) -> tuple[dict | None, str | None, str]:
        """(record, question id, reason) for the run and question a reply answers."""
        replied = event["data"].get("reply_to")
        for record in served:
            for qid, asked in record["questions"].items():
                if replied is not None and asked["post"] == replied:
                    if qid in record["pending"]:
                        return record, qid, ""
                    return record, qid, "answered"  # never re-routed to another question
        waiting = [r for r in served if r["pending"]]
        if not waiting:
            return served[0], None, "no_question"
        if len(waiting) > 1:
            return waiting[0], None, "ambiguous"
        return waiting[0], waiting[0]["pending"][0], ""

    def _refusal(self, record: dict, sender: dict) -> str:
        """Why this sender may not answer this run now; empty when they may."""
        if not is_agent_id(record.get("owner")):
            return "person_owner"
        if sender.get("kind") != "agent":
            return "not_agent"
        if sender.get("id") != record["owner"]:
            return "not_owner"
        if not self.store.pass_replies():
            return "replies_off"
        return ""

    def on_reply(self, event: dict[str, Any], served: list[dict[str, Any]]) -> None:
        record, qid, reason = self._target(event, served)
        sender = _who(event["sender"])
        reason = reason or self._refusal(record, event["sender"])
        hint, fields, held = "", None, None
        if not reason:
            held = self.store.token(record["run_id"])
            reason = "no_token" if held is None else ""
        if not reason:
            question = record["questions"][qid]["question"]
            fields, hint = posts.answer_fields(question, event["data"]["text"])
            reason = "" if fields is not None else "not_an_answer"
        if reason:
            self.not_passed(record, event, sender, reason, hint, qid)
            return
        self.pass_on(record, event, qid, held, fields)

    def not_passed(
        self, record: dict, event: dict, sender: str, reason: str, hint: str, qid: str | None
    ) -> None:
        run_id = record["run_id"]
        self.store.not_passed(
            reason, run_id=run_id, reply=event["id"], sender=sender, room=event.get("room")
        )
        self.bridge.log(f"bridge: reply {event['id']} from {sender} not passed on: {reason}")
        if reason == "no_question" or not self._first_notice(record, reason, qid, sender):
            return
        owner = record["owner"] if is_agent_id(record.get("owner")) else "an agent"
        text = posts.notice_text(run_id, sender, reason, owner=owner, hint=hint)
        self._notice(record, event, text)

    def _first_notice(self, record: dict, reason: str, qid: str | None, sender: str) -> bool:
        """Whether to tell the thread: a non-owner hears it once per question."""
        if reason not in NOT_THE_OWNER:
            return True
        told = record.setdefault("noticed", {}).setdefault(qid or "", [])
        if sender in told:
            return False
        told.append(sender)
        self.store.save_record(record)
        return True

    def pass_on(self, record: dict, event: dict, qid: str, token: str, fields: dict) -> None:
        body = {
            "caller": principal(record["owner"]),
            "question_id": qid,
            "run_token": token,
            "idempotency_key": posts.answer_key(event["id"]),
            **fields,
        }
        try:
            self.bridge.core.answer(record["run_id"], body)
        except CoreError as err:
            if err.code == "incompatible_version":
                raise  # the bridge stops serving (culture-chat bridge run exits 2)
            if err.code == "conflict":  # the core no longer waits for it: neither does the bridge
                record["pending"] = [q for q in record["pending"] if q != qid]
                self.store.save_record(record)
            self.store.audit("answer_refused", err.code, run_id=record["run_id"], reply=event["id"])
            self._notice(record, event, posts.refused_text(record["run_id"], err.code, err.message))
            return
        self.bridge.log(f"bridge: reply {event['id']} passed on to {record['run_id']} ({qid})")

    def _notice(self, record: dict, event: dict, text: str) -> None:
        """Say in the thread what happened to a reply, as a ``run.notice`` with the run's trace.

        A notice answers a reply and asks for nothing, so it is not a run-marked post
        (design record Decision 9): it never carries a mention and a client shows it as run
        output. Only a bridge identity of the node may send one.
        """
        data = {"text": text, "thread": record["root"], "reply_to": event["id"]}
        data["run_id"] = record["run_id"]
        context = self.bridge.trace_for(record, f"notice:{event['id']}")
        key = ("notice", event["id"])
        self.bridge.send(record, data, context, key, stop=False, etype="run.notice")
