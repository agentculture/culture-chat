"""A stand-in for the model gateway on loopback: its status fields, embeddings and chat routes.

It answers the four top-level admission fields of the gateway's ``GET /status`` (lobes-cli
0.99.0, issue 346: ``admit``, ``at``, ``stale_after_s``, ``reason``) as the test sets them,
``POST /v1/embeddings`` with a vector of the asked dimensions, and ``POST /v1/chat/completions``
(the compact program) with :attr:`StandIn.chat_text`. It counts every request itself, so a test
reads the count from the stand-in and never from the program's own log. No test reaches a real
gateway or a model.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def now_rfc3339(offset_s: float = 0.0) -> str:
    stamp = datetime.now(UTC).timestamp() + offset_s
    return datetime.fromtimestamp(stamp, UTC).isoformat().replace("+00:00", "Z")


@dataclass
class Counts:
    status: int = 0
    embeddings: int = 0
    chats: int = 0
    in_flight: int = 0
    most_in_flight: int = 0
    bodies: list[dict] = field(default_factory=list)
    auth: list[str | None] = field(default_factory=list)


class StandIn:
    """The gateway's stand-in. ``admit`` is ``True``, ``False`` (hold) or ``None`` (the field
    absent); ``status_body`` replaces the whole status when set; ``embed_status`` the answer of
    the embeddings route; ``delay`` holds each embedding request that many seconds;
    ``embed_body`` replaces a 200 answer's body; ``trickle_s`` sends that body one byte at a time,
    that many seconds apart; ``status_for`` maps an input text to the status it is answered
    with (a failure of that one message)."""

    def __init__(self) -> None:
        self.admit: bool | None = True
        self.stale_after_s: float = 10.0
        self.at_offset_s: float = 0.0
        self.status_body: bytes | None = None
        self.embed_status = 200
        self.chat_status = 200
        self.chat_text = "The gist: they agreed on the plan."
        self.delay = 0.0
        self.embed_body: bytes | None = None
        self.trickle_s = 0.0
        self.status_for: dict[str, int] = {}
        #: The body of every answer other than 200 to a model request.
        self.refusal_body = b"{}"
        self.counts = Counts()
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def status(self) -> bytes:
        if self.status_body is not None:
            return self.status_body
        body: dict[str, Any] = {"busy": False}
        if self.admit is not None:
            body.update(
                admit=self.admit,
                at=now_rfc3339(self.at_offset_s),
                stale_after_s=self.stale_after_s,
            )
            if not self.admit:
                body["reason"] = "pressure"
        return json.dumps(body).encode()

    def embedding(self, body: dict) -> bytes:
        if self.embed_body is not None:
            return self.embed_body
        vector = vector_for(str(body.get("input")), int(body.get("dimensions", 768)))
        answer = {"data": [{"index": 0, "embedding": vector}], "model": body.get("model")}
        return json.dumps(answer).encode()


def vector_for(text: str, dimensions: int) -> list[float]:
    """A deterministic vector of ``dimensions`` values (the stand-in is not a model)."""
    seed = sum(text.encode()) % 97
    return [((seed + i) % 13) / 13.0 + 0.01 for i in range(dimensions)]


def _handler(gateway: StandIn) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:  # quiet: the test reads the counts
            return

        def _send(self, status: int, body: bytes, trickle_s: float = 0.0) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not trickle_s:
                self.wfile.write(body)
                return
            try:
                for i in range(len(body)):
                    self.wfile.write(body[i : i + 1])
                    threading.Event().wait(trickle_s)
            except OSError:
                return  # the client cut the request: what the trickle is there to show

        def do_GET(self) -> None:  # noqa: N802 (the standard library's name)
            with gateway.lock:
                gateway.counts.status += 1
            if self.path != "/status":
                self._send(404, b"{}")
                return
            self._send(200, gateway.status())

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            with gateway.lock:
                counts = gateway.counts
                if self.path == "/v1/chat/completions":
                    counts.chats += 1
                else:
                    counts.embeddings += 1
                counts.in_flight += 1
                counts.most_in_flight = max(counts.most_in_flight, counts.in_flight)
                counts.bodies.append(body)
                counts.auth.append(self.headers.get("Authorization"))
            try:
                threading.Event().wait(gateway.delay)
                if self.path == "/v1/chat/completions":
                    self._chat(body)
                    return
                status = gateway.status_for.get(str(body.get("input")), gateway.embed_status)
                if self.path != "/v1/embeddings" or status != 200:
                    self._send(status if status != 200 else 404, gateway.refusal_body)
                    return
                self._send(200, gateway.embedding(body), gateway.trickle_s)
            finally:
                with gateway.lock:
                    gateway.counts.in_flight -= 1

        def _chat(self, body: dict) -> None:
            if gateway.chat_status != 200:
                self._send(gateway.chat_status, gateway.refusal_body)
                return
            message = {"role": "assistant", "content": gateway.chat_text}
            answer = {"choices": [{"index": 0, "message": message}], "model": body.get("model")}
            self._send(200, json.dumps(answer).encode())

    return Handler


@contextmanager
def stand_in() -> Iterator[StandIn]:
    gateway = StandIn()
    thread = threading.Thread(target=gateway.server.serve_forever, daemon=True)
    thread.start()
    try:
        yield gateway
    finally:
        gateway.server.shutdown()
        gateway.server.server_close()
