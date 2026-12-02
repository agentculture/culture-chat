"""The run bridge: a client of the culture-agents core and of the local chat node.

One :meth:`Bridge.step` reads each served run's new events from the core and
posts its questions and its terminal state into the run's conversation, once per
run event, then handles the chat events that arrived (replies,
:mod:`culture_chat.bridge.replies`). It keeps nothing in memory that it needs
after a restart: every decision is in the store (:mod:`culture_chat.bridge.store`).

What it never does: start, steer, cancel or supervise a run; send presence; post
outside the conversation a run was submitted with; serve a run of another host.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from culture_chat.bridge import posts, trace, unixhttp
from culture_chat.bridge.backoff import Backoff
from culture_chat.bridge.core import CoreClient, CoreError
from culture_chat.bridge.replies import ReplyHandler
from culture_chat.bridge.store import BridgeStore
from culture_chat.client import ChatError, Client

TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out", "unanswered", "unknown"})
PAGE = 500  # events per read; halved (down to 1) while an answer is over the size cap


class Bridge:
    def __init__(
        self,
        chat: Client,
        core: CoreClient,
        store: BridgeStore,
        *,
        log: Callable[[str], None] | None = None,
        backoff: Backoff | None = None,
    ):
        self.chat, self.core, self.store = chat, core, store
        self.me = dict(chat.welcome["participant"])
        self.log = log or (lambda line: None)
        self.node = ""
        self.replies = ReplyHandler(self)
        self.backoff = backoff or Backoff()
        self._limits: dict[str, int] = {}  # run id -> the page size that fits the cap

    def start(self) -> None:
        """Check the core's version and node, then follow the chat from where it stopped."""
        self.node = self.core.node
        self.chat.subscribe(after=self.store.chat_position())

    def step(self, wait: float = 0.2) -> None:
        # A snapshot: serving a run rewrites its record file.
        for record in tuple(self.store.records()):
            self.serve(record)
        self.replies.handle(wait)

    # -- runs -> chat -------------------------------------------------------------

    def serve(self, record: dict[str, Any]) -> None:
        if not self._servable(record) or not self.backoff.ready(record["run_id"]):
            return
        while True:
            page = self._read_page(record)
            if page is None or not self._apply_events(record, page["events"]):
                return
            if not page["more"]:
                return

    def _servable(self, record: dict[str, Any]) -> bool:
        """Whether the run is one to serve now; a run that is not is skipped, with its reason."""
        if record.get("done") or record.get("skip"):
            return False
        run_id = record["run_id"]
        if run_id.split("-", 1)[0] != self.node:
            self._skip(record, "other_member", f"the run is on {run_id.split('-', 1)[0]}")
            return False
        if record.get("room") is None:
            self._skip(record, "no_conversation", "", audit=False)
            return False
        return True

    def _read_page(self, record: dict[str, Any]) -> dict[str, Any] | None:
        """The run's next page of events, or ``None`` when it cannot be read now.

        An answer over the size cap is not "unavailable": the page is read again at half
        the size, down to one event, and each over-size answer is logged.
        """
        run_id = record["run_id"]
        limit = self._limits.get(run_id, PAGE)
        while True:
            try:
                page = self.core.events(run_id, after=record["cursor"], limit=limit)
            except CoreError as err:
                if err.code != "too_large" or limit == 1:
                    self._read_failed(record, err)
                    return None
                self.log(
                    f"bridge: reading {run_id}: a page of {limit} events is over the "
                    f"{unixhttp.MAX_RESPONSE}-byte cap; reading {limit // 2} at a time"
                )
                limit //= 2
                continue
            self._limits[run_id] = limit
            self.backoff.ok(run_id)
            return page

    def _read_failed(self, record: dict[str, Any], err: CoreError) -> None:
        run_id = record["run_id"]
        if err.code == "incompatible_version":
            self.store.audit("bridge_stopped", err.code, run_id=run_id, detail=err.message)
            raise err  # culture-chat bridge run stops (exit 2) rather than fail every poll
        if err.code == "not_found":
            self._skip(record, "not_found", err.message)
        elif err.code == "too_large":
            self._skip(
                record,
                "stalled",
                f"event {record['cursor'] + 1} alone is larger than the bridge's "
                f"{unixhttp.MAX_RESPONSE}-byte cap, and the control API has no way to move "
                "past an event without reading it; the run's later events are not posted",
            )
        elif self.backoff.failed(run_id, str(err)):
            self.log(f"bridge: reading {run_id}: {err} (retrying with backoff)")

    def _apply_events(self, record: dict[str, Any], events: list[dict[str, Any]]) -> bool:
        """Handle a page's events in order; ``False`` stops serving the run."""
        for event in events:
            if event.get("caller_ref") != record["caller_ref"]:
                self._skip(record, "caller_ref_mismatch", f"event {event['cursor']}")
                return False
            if not self._handle(record, event):
                return False
            record["cursor"] = event["cursor"]
            self.store.save_record(record)
        return True

    def _handle(self, record: dict[str, Any], event: dict[str, Any]) -> bool:
        """Act on one run event; ``False`` stops serving the run (its record says why)."""
        kind, data, cursor = event["kind"], event["data"], event["cursor"]
        if kind == "run.output" and data["channel"] == "text":
            record["output"] = (record["output"] + data["text"])[-posts.OUTPUT_TAIL :]
        elif kind == "run.question":
            question = data["question"]
            text = posts.question_text(record["run_id"], question, record["owner"])
            post = self._post(record, "question", text, cursor)
            if post is None:
                return False
            record["questions"][question["id"]] = {"post": post, "question": question}
            record["pending"].append(question["id"])
        elif kind == "run.answer":
            record["pending"] = [q for q in record["pending"] if q != data["question_id"]]
        elif kind == "run.state":
            record["state"] = data["to"]
            if data["to"] in TERMINAL:
                text = posts.result_text(
                    record["run_id"], data["to"], data.get("reason"), record["output"]
                )
                if self._post(record, "result", text, cursor) is None:
                    return False
                record.update(done=True, pending=[])
                self.store.forget_token(record["run_id"])
        return True

    def _post(self, record: dict[str, Any], kind: str, text: str, cursor: int) -> str | None:
        """Post run text into the conversation, marked as run output; once per run event."""
        run_id = record["run_id"]
        data: dict[str, Any] = {"text": text, "run": {"run_id": run_id, "kind": kind}}
        if record.get("root"):
            data["thread"] = record["root"]
        context = self.trace_for(record, str(cursor))
        sent = self.send(record, data, context, (run_id, cursor))
        if sent is not None and not record.get("root"):
            record["root"] = sent  # the run's first post opens its thread
        return sent

    def trace_for(self, record: dict[str, Any], key: str) -> dict[str, str] | None:
        """The ``trace`` of a post: a child of the run's root span, from the core's own value.

        The run is read when the post is made, because the sampled flag is the core's
        state at the time of the read; if the core cannot be reached the last value read
        is used. A run with no trace context (a record from an older bridge, or an answer
        without one) is posted about without any, and the audit says so, once per run.
        """
        try:
            run = self.core.run(record["run_id"])
        except CoreError as err:
            if err.code == "incompatible_version":
                raise
            run = {"trace": record.get("trace")}
        run_trace = run.get("trace")
        if run_trace:
            if record.get("trace") != run_trace:
                record["trace"] = run_trace
                self.store.save_record(record)
            return trace.child(run_trace["traceparent"], key)
        if not record.get("no_trace_audited"):
            record["no_trace_audited"] = True
            self.store.save_record(record)
            self.store.audit("posted_without_trace", "no_trace_context", run_id=record["run_id"])
        return None

    def send(
        self,
        record: dict[str, Any],
        data: dict,
        context: dict | None,
        key: tuple,
        stop: bool = True,
        etype: str = "message.post",
    ) -> str | None:
        """One event (a ``message.post``, or a ``run.notice``) in the run's room, joining it
        first if need be.

        A refusal stops serving the run when ``stop`` (run output that cannot be
        posted), else it is only audited (a notice about a reply).
        """
        request = posts.request_key(*key)
        for attempt in (1, 2):
            try:
                return self.chat.send(
                    etype, data, room=record["room"], trace=context, request=request
                )
            except ChatError as err:
                if err.code == "not_member" and attempt == 1:
                    try:
                        self.chat.join(record["room"])
                    except ChatError:
                        pass
                    continue
                if stop:
                    self._skip(record, f"chat_refused_{err.code}", err.detail)
                else:
                    self.store.audit("notice_refused", err.code, run_id=record["run_id"])
                return None
        return None  # pragma: no cover

    def _skip(self, record: dict[str, Any], reason: str, detail: str, audit: bool = True) -> None:
        record["skip"] = reason
        if detail:
            record["skip_detail"] = detail
        self.store.save_record(record)
        if audit:
            self.store.audit("run_not_served", reason, run_id=record["run_id"], detail=detail)
            self.log(f"bridge: not serving {record['run_id']}: {reason} {detail}".rstrip())
