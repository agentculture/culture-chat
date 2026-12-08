"""The model gateway's HTTP API, as the embed program uses it: its status and its embeddings.

With ``culture_chat/compact/gateway.py``, which builds on this client, the only modules of
culture-chat that open an HTTP client (the owner's answer to q1 of the D3 part two spec lifts the
ban for the embed and compact modules by name; ``tests/test_boundaries.py`` names both files).
It speaks to one loopback address (``config.loopback``; checked again here, so no connection is
ever made to another host), follows no redirect, and reads at most :data:`MAX_BODY` bytes of an
answer. Each request has one deadline for the whole of it (connect, send, the answer read in
full; ``seconds``), and is cut at once when the program's stop is set: a watch looks at both
every :data:`WATCH_SECONDS`, so a gateway that trickles its answer holds a request no longer than
its deadline, and SIGTERM is seen within about that interval even during a request.

- ``GET /status``: the admission signal (``admission.read_admission``), within
  :data:`STATUS_SECONDS`. Any failure to read it is "do not send".
- ``POST /v1/embeddings``: ``{"model": <model>, "input": <text>, "dimensions": 256,
  "prompt_name": <prompt name>}`` with the key as ``Authorization: Bearer``, within
  :data:`EMBED_SECONDS`. The model and the prompt name are the node's setting
  (``config.EmbedConfig``; by default ``gemma2-embed`` and ``document``, design record Decision
  10's model and its "document prompt", named as the EmbeddingGemma checkpoint's prompt table
  names it, lobes-cli ``docs/embeddinggemma-2.md``); a prompt name of ``None`` leaves the field
  out. The dimensions are 256, the database column's size. Seen answered by a live gateway (lobes
  model gateway 0.99.0) with one vector of 256 numbers for ``gemma2-embed`` with ``document``,
  and for ``Qwen/Qwen3-Embedding-0.6B`` with and without a prompt name. The answer must be one
  vector of 256 finite numbers, each within float32's range (pgvector stores float32).

Every failure is a :class:`GatewayError` whose text is built from fixed words, a status number
and an exception's type: never the message's text, the key, or the gateway's own answer. The key
is checked before it is put in a header (:func:`key_ok`), so the HTTP library never quotes it.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import math
import re
import socket
import threading
import time
from dataclasses import dataclass

from culture_chat.embed.admission import Admission, read_admission
from culture_chat.embed.config import MODEL, PROMPT_NAME

DIMENSIONS = 256
#: The deadline of a whole request, in seconds: the status, and one embedding.
STATUS_SECONDS = 1.0
EMBED_SECONDS = 30.0
MAX_BODY = 1024 * 1024
#: How often a request in flight looks at its deadline and at the program's stop, in seconds.
WATCH_SECONDS = 0.1
#: The largest magnitude a float32 holds; a larger finite number is refused here, before the
#: database is asked (pgvector would refuse it).
FLOAT32_MAX = 3.4028234663852886e38
#: The gateway's key: printable ASCII without a space or a control character, at most this long.
MAX_KEY = 512
_KEY = re.compile(r"[!-~]{1,%d}" % MAX_KEY, re.ASCII)
KEY_RULE = f"printable ASCII without spaces or control characters, at most {MAX_KEY} characters"

#: What a failure says about the gateway (``GatewayError.kind``):
#: ``WIDE``, the gateway as a whole (unreachable, 429, a redirect, the program stopping, an
#: unusable key, or a status of :data:`NOT_THE_REQUEST`): no message is to blame. ``SUSPECT``, a
#: 5xx, a deadline passed or an answer broken off: that message or the gateway, told apart by the
#: caller over several messages. ``MESSAGE``, the answer for that message cannot be used (not 256
#: numbers in float32's range, larger than ``MAX_BODY``, or any other 4xx).
WIDE, SUSPECT, MESSAGE = "gateway", "suspect", "message"
#: The 4xx statuses that say nothing about the request's content, with what each means: the key
#: was not accepted, or the gateway has no route for the model. A gateway of a mesh answers 404
#: for a model while the machine that serves it is away, and for a name it does not know; either
#: way the next message would get the same answer, so the work is kept and tried again, never
#: set aside.
NOT_THE_REQUEST = {
    401: "the key was not accepted",
    403: "the key was not accepted",
    404: "no route for the model now, or the gateway does not know its name",
}
#: A 503 whose body names one of these as its ``error.code`` is about the model's route too: the
#: lobes gateway answers ``role_unverified`` while the machine that serves the model is known to
#: the mesh and not verified yet (it has just started). Only the code is read, against this
#: list; nothing of the body is kept or logged.
ROUTE_CODES = {"role_unverified": "the machine that serves the model is not verified yet"}
STOPPING = "the program is stopping"


class GatewayError(Exception):
    """A request failed. ``permanent``: the gateway refused this message (a 4xx other than 429
    and those of :data:`NOT_THE_REQUEST`), so it is not tried again. ``kind``: :data:`WIDE`,
    :data:`SUSPECT` or :data:`MESSAGE`. ``status``: the answer's status, when there was one.
    ``not_request``: the answer was about the key or the model's route (:func:`status_error`),
    so no message or stretch is to blame and the same request is sent again later."""

    def __init__(
        self,
        why: str,
        permanent: bool = False,
        kind: str = WIDE,
        status: int | None = None,
        not_request: bool = False,
    ):
        super().__init__(why)
        self.permanent = permanent
        self.kind = MESSAGE if permanent else kind
        self.status = status
        self.not_request = not_request


def key_ok(key: object) -> bool:
    """Whether ``key`` may go in a header: :data:`KEY_RULE`."""
    return isinstance(key, str) and _KEY.fullmatch(key) is not None


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes


class _Watch:
    """Cuts one connection when its deadline passes or the program's stop is set."""

    def __init__(self, conn: http.client.HTTPConnection, deadline: float, stop):
        # The socket itself: the connection drops its own reference when the answer will close
        # the connection, while the answer goes on reading from the same socket.
        self._sock, self._deadline, self._stop = conn.sock, deadline, stop
        self.why = ""
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, name="culture-chat-gateway", daemon=True)

    def __enter__(self) -> _Watch:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._done.set()
        self._thread.join()

    def error(self, otherwise: str) -> GatewayError:
        """The failure of a request that ended badly: the watch's reason if it cut it."""
        kind = WIDE if self.why == STOPPING else SUSPECT
        return GatewayError(self.why or otherwise, kind=kind)

    def _run(self) -> None:
        while not self._done.wait(WATCH_SECONDS):
            if self._stop is not None and self._stop.is_set():
                self.why = STOPPING
            elif time.monotonic() >= self._deadline:
                self.why = "no full answer within the deadline"
            else:
                continue
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed: the request has ended anyway
            return


class Gateway:
    def __init__(
        self,
        address: tuple[str, int],
        key: str,
        stop: threading.Event | None = None,
        model: str = MODEL,
        prompt_name: str | None = PROMPT_NAME,
    ):
        host, port = address
        if not ipaddress.ip_address(host).is_loopback:  # never a request to another host
            raise ValueError("the gateway is reached on loopback only")
        self._host, self._port, self._key, self._stop = host, int(port), key, stop
        #: The embedding request's model and ``prompt_name`` (``None``: no such field).
        self.model, self.prompt_name = model, prompt_name

    def call(self, method: str, path: str, body: bytes | None, seconds: float) -> Answer:
        """One request, done within ``seconds`` in all; :class:`GatewayError` when it fails."""
        if not key_ok(self._key):
            raise GatewayError(f"the gateway key is not usable ({KEY_RULE})")
        if self._stop is not None and self._stop.is_set():
            raise GatewayError(STOPPING)
        deadline = time.monotonic() + seconds
        conn = http.client.HTTPConnection(self._host, self._port, timeout=seconds)
        try:
            try:
                conn.connect()
            except Exception as err:  # any failure of the library, named by its type only
                raise GatewayError(
                    f"the gateway could not be reached: {type(err).__name__}"
                ) from None
            with _Watch(conn, deadline, self._stop) as watch:
                try:
                    answer = self._exchange(conn, method, path, body)
                except Exception as err:  # any failure of the library, named by its type only
                    raise watch.error(
                        f"the gateway's answer broke off: {type(err).__name__}"
                    ) from None
            if watch.why:  # cut while the answer was read: what was read is not the answer
                raise watch.error("")
        finally:
            conn.close()
        if len(answer.body) > MAX_BODY:
            if answer.status != 200:  # a refusal is read by its status: its body is not needed
                return Answer(answer.status, b"")
            raise GatewayError("the gateway's answer is larger than 1 MiB", kind=MESSAGE)
        return answer

    def _exchange(
        self, conn: http.client.HTTPConnection, method: str, path: str, body: bytes | None
    ) -> Answer:
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self._key}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        data = response.read(MAX_BODY + 1)
        if response.length and len(data) <= MAX_BODY:  # fewer bytes than it announced
            raise http.client.IncompleteRead(b"", response.length)
        return Answer(response.status, data)

    def admission(self) -> Admission:
        """The gateway's signal now; "do not send" when it cannot be read."""
        try:
            answer = self.call("GET", "/status", None, STATUS_SECONDS)
        except GatewayError as err:
            return Admission(False, f"the gateway's status could not be read ({err})")
        if answer.status != 200:
            return Admission(False, f"the gateway's status answered {answer.status}")
        return read_admission(answer.body)

    def embed(self, text: str) -> list[float]:
        """The vector of one text; :class:`GatewayError` (without the text) when it fails."""
        request: dict[str, object] = {
            "model": self.model,
            "input": text,
            "dimensions": DIMENSIONS,
        }
        if self.prompt_name is not None:
            request["prompt_name"] = self.prompt_name
        answer = self.call("POST", "/v1/embeddings", json.dumps(request).encode(), EMBED_SECONDS)
        if answer.status != 200:
            raise status_error(answer.status, answer.body)
        return _vector(answer.body)


def status_error(status: int, body: bytes = b"") -> GatewayError:
    """The failure an answer to a model request stands for, by its status other than 200 (and,
    for a 503, the ``error.code`` of ``body``: :data:`ROUTE_CODES`)."""
    why = f"the gateway answered {status}"
    route = NOT_THE_REQUEST.get(status) or (ROUTE_CODES.get(_code(body)) if status == 503 else None)
    if route is not None:
        return GatewayError(f"{why} ({route})", status=status, not_request=True)
    if status == 429:
        return GatewayError(why, status=status)
    if 400 <= status < 500:
        return GatewayError(why, permanent=True, status=status)
    return GatewayError(why, kind=SUSPECT if status >= 500 else WIDE, status=status)


def _code(body: bytes) -> str:
    """The ``error.code`` of a refusal's body, or "" when it has none."""
    try:
        code = json.loads(body)["error"]["code"]
    except (ValueError, LookupError, TypeError):
        return ""
    return code if isinstance(code, str) else ""


def _vector(body: bytes) -> list[float]:
    try:
        vector = json.loads(body)["data"][0]["embedding"]
    except (ValueError, LookupError, TypeError):
        raise GatewayError("the gateway's answer holds no embedding", kind=MESSAGE) from None
    good = isinstance(vector, list) and len(vector) == DIMENSIONS
    if not good or not all(_finite(value) for value in vector):
        raise GatewayError(
            f"the gateway's answer is not {DIMENSIONS} finite numbers in float32's range",
            kind=MESSAGE,
        )
    return [float(value) for value in vector]


def _finite(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and abs(value) <= FLOAT32_MAX
    except OverflowError:  # an int too large for a float
        return False
