"""A fake culture-agents core that speaks control API 4.0 over a Unix socket.

Every request it receives and every answer it sends is validated against the
schemas the bridge vendors (``culture_chat/bridge/agents_contract``); a request
that does not validate is answered ``invalid`` and recorded in
:attr:`FakeCore.problems`, so a test can assert the bridge never sent one. It keeps
only the token's SHA-256, checks it on ``answer``, and records every accepted
answer as a ``run.answer`` event, as the real core does. A repeated submit
``idempotency_key`` is a replay: ``{"run", "replayed": true}`` and no token, as
the real core answers since culture-agents ``4ba1948``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from culture_chat.bridge import contract

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "unanswered", "unknown"}


def ulid() -> str:
    return "".join(secrets.choice(_CROCKFORD) for _ in range(26))


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _error(code: str, message: str, retryable: bool = False, **extra: Any) -> dict:
    return {"error": {"code": code, "message": message, "retryable": retryable, **extra}}


_STATUS = {
    "invalid": 400,
    "denied": 403,
    "not_found": 404,
    "conflict": 409,
    "unsupported": 422,
    "incompatible_version": 412,
}


class FakeCore:
    def __init__(self, socket_path: Path, node: str = "thor", api: str = "4.0"):
        self.path, self.node, self.api = Path(socket_path), node, api
        #: The flags the fake puts on a run's ``trace`` ("01": exporting); ``None``: no trace.
        self.flags: str | None = "01"
        self.runs: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str, Any]] = []
        self.problems: list[str] = []
        #: Submit idempotency key -> run id (a repeat is a replay).
        self.keys: dict[str, str] = {}
        #: How many submits to take and then answer with nothing (a lost answer).
        self.drop_submit_answers = 0
        #: Answer shapes to send broken (a required field dropped, not validated).
        self.corrupt: set[str] = set()
        #: Answer shape -> fields to add to its answer, sent without validating (a core of a
        #: newer minor that breaks its promise to answer a 4.0 caller in 4.0 shapes).
        self.extra: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self._server: socketserver.UnixStreamServer | None = None

    # -- life -----------------------------------------------------------------

    def start(self) -> FakeCore:
        core = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                core._serve(self, "GET")

            def do_POST(self) -> None:
                core._serve(self, "POST")

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self._server = Server(str(self.path), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            self.path.unlink(missing_ok=True)  # a core started again binds the same path

    # -- driving runs (what a harness would do) ---------------------------------

    def event(self, run_id: str, kind: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            run = self.runs[run_id]
            body = {"run_id": run_id, "cursor": len(run["events"]) + 1, "time": now()}
            body.update(kind=kind, data=data)
            if "caller_ref" in run["run"]:
                body["caller_ref"] = run["run"]["caller_ref"]
            self._valid("event", body)
            run["events"].append(body)
            run["run"]["cursor"] = body["cursor"]
            if kind == "run.state":
                self._set_state(run["run"], data["to"])
            return body

    def _set_state(self, run: dict[str, Any], state: str) -> None:
        run.update(state=state, updated_at=now())
        if state == "running":
            run["started_at"] = run["started_at"] or now()
        if state in TERMINAL:
            run.update(terminal=True, ended_at=now(), live_control=False)

    def state(self, run_id: str, to: str, reason: str | None = None) -> None:
        self.event(
            run_id,
            "run.state",
            {"from": self.runs[run_id]["run"]["state"], "to": to, "reason": reason},
        )

    def say(self, run_id: str, text: str) -> None:
        self.event(run_id, "run.output", {"channel": "text", "text": text})

    def ask(self, run_id: str, text: str, kind: str = "question", choices=()) -> str:
        agent = run_id.split(".run.", 1)[0]
        qid = f"{agent}.qst.{ulid()}"
        question = {
            "id": qid,
            "kind": kind,
            "text": text,
            "choices": [{"id": c, "label": c.title()} for c in choices],
            "free_text": kind == "question",
            "multiple": False,
            "answer_by": "2099-01-01T00:00:00Z",
        }
        self.event(run_id, "run.question", {"question": question})
        self.runs[run_id]["pending"][qid] = question
        return qid

    def answers(self, run_id: str) -> list[dict[str, Any]]:
        return [e for e in self.runs[run_id]["events"] if e["kind"] == "run.answer"]

    # -- the control API ----------------------------------------------------------

    def _valid(self, shape: str, payload: Any) -> None:
        wrong = contract.problems(shape, payload)
        if wrong:
            raise AssertionError(f"the fake core built an invalid {shape}: {wrong[0]}")

    def _serve(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        url = urlsplit(handler.path)
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        self.requests.append((method, url.path, body))
        status, shape, answer = self._route(method, url, body, handler.headers)
        if shape == "submit_response" and self.drop_submit_answers > 0:
            self.drop_submit_answers -= 1
            handler.close_connection = True  # taken, but the caller never hears so
            return
        if not 200 <= status < 300:
            shape = "error"
        if shape in self.corrupt:
            answer = {k: v for k, v in answer.items() if k not in ("state", "more")}
        elif shape in self.extra:
            answer = {**answer, **self.extra[shape]}
        else:
            self._valid(shape, answer)
        data = json.dumps(answer).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def _route(self, method: str, url: Any, body: Any, headers: Any) -> tuple[int, str, Any]:
        parts = [unquote(p) for p in url.path.split("/") if p]
        if parts == ["v1", "version"]:
            return (
                200,
                "version",
                {"api_version": self.api, "core_version": "0.0.0", "node": self.node},
            )
        sent = headers.get("Agents-Api-Version", "")
        if sent.split(".")[0] != self.api.split(".")[0]:
            versions = {"client_api_version": sent or "0.0", "server_api_version": self.api}
            return 412, "error", _error("incompatible_version", "versions differ", **versions)
        if method == "POST" and parts == ["v1", "runs"]:
            return self._submit(body)
        if len(parts) >= 3 and parts[:2] == ["v1", "runs"]:
            run = self.runs.get(parts[2])
            if run is None:
                return 404, "error", _error("not_found", f"no run {parts[2]}", run_id=parts[2])
            if method == "GET" and len(parts) == 3:
                return 200, "run", self._served(run)
            if method == "GET" and parts[3:] == ["events"]:
                query = parse_qs(url.query)
                after = int(query.get("after", ["0"])[0])
                limit = int(query.get("limit", ["500"])[0])
                events = [e for e in run["events"] if e["cursor"] > after]
                page = {"run_id": parts[2], "events": events[:limit]}
                page.update(last_cursor=run["run"]["cursor"], more=len(events) > limit)
                return 200, "event_page", page
            if method == "POST" and parts[3:] == ["answer"]:
                return self._answer(run, body)
        return 404, "error", _error("not_found", "no such route")

    def _submit(self, body: Any) -> tuple[int, str, Any]:
        wrong = contract.problems("submit_request", body)
        if wrong:
            self.problems.append(wrong[0])
            return 400, "error", _error("invalid", wrong[0])
        if body["agent_id"].split("-", 1)[0] != self.node:
            return 422, "error", _error("unsupported", "another node", capability="placement")
        key = body.get("idempotency_key")
        if key in self.keys:
            first = self.runs[self.keys[key]]
            return 201, "submit_response", {"run": self._served(first), "replayed": True}
        ident = ulid()
        run = {
            "id": f"{body['agent_id']}.run.{ident}",
            "agent_id": body["agent_id"],
            "session_id": f"{body['agent_id']}.ses.{ident}",
            "harness": body["harness"],
            "repo": body["repo"],
            "task": body["task"],
            "owner": body["caller"],
            "idempotency_key": body.get("idempotency_key"),
            "deadline": body.get("deadline"),
            "state": "queued",
            "state_reason": None,
            "terminal": False,
            "created_at": now(),
            "updated_at": now(),
            "started_at": None,
            "ended_at": None,
            "cursor": 0,
            "live_control": True,
            "worker_pid": 4242,
            "branch": None,
        }
        if "caller_ref" in body:
            run["caller_ref"] = body["caller_ref"]
        token = secrets.token_urlsafe(32)
        if key is not None:
            self.keys[key] = run["id"]
        self.runs[run["id"]] = {
            "run": run,
            "events": [],
            "hash": hashlib.sha256(token.encode()).hexdigest(),
            "pending": {},
        }
        self.event(run["id"], "run.state", {"from": None, "to": "queued", "reason": None})
        self.runs[run["id"]]["ids"] = (secrets.token_hex(16), secrets.token_hex(8))
        return (
            201,
            "submit_response",
            {"run": self._served(self.runs[run["id"]]), "run_token": token},
        )

    def traceparent(self, run_id: str) -> str:
        """The run's ``traceparent`` as the core serves it now (random ids, never derived)."""
        trace_id, root = self.runs[run_id]["ids"]
        return f"00-{trace_id}-{root}-{self.flags}"

    def _served(self, run: dict[str, Any]) -> dict[str, Any]:
        """The run as the core serves it: with ``trace``, which it never stores."""
        served = dict(run["run"])
        if self.flags is not None and "ids" in run:
            served["trace"] = {"traceparent": self.traceparent(served["id"])}
        return served

    def _answer(self, run: dict[str, Any], body: Any) -> tuple[int, str, Any]:
        wrong = contract.problems("answer_request", body)
        if wrong:
            self.problems.append(wrong[0])
            return 400, "error", _error("invalid", wrong[0], field="/run_token")
        given = hashlib.sha256(body["run_token"].encode()).hexdigest()
        if not hmac.compare_digest(given, run["hash"]):
            return 403, "error", _error("denied", "only the run's submitter controls it")
        question = run["pending"].pop(body["question_id"], None)
        if question is None:
            return 409, "error", _error("conflict", "no pending question", run_id=run["run"]["id"])
        action = {
            "id": f"{run['run']['agent_id']}.act.{ulid()}",
            "run_id": run["run"]["id"],
            "kind": "answer",
            "caller": body["caller"],
            "requested_at": now(),
            "idempotency_key": body.get("idempotency_key"),
            "outcome": "accepted",
            "error": None,
        }
        data = {"question_id": body["question_id"], "action": action}
        data.update({k: body[k] for k in ("decision", "choice_ids", "answer") if k in body})
        self.event(run["run"]["id"], "run.answer", data)
        return 202, "accepted_response", {"action": action}
