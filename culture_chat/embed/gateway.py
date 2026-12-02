"""The model gateway's HTTP API, as the embed program uses it: its status and its embeddings.

With ``culture_chat/compact/gateway.py``, which builds on this client, the only modules of
culture-chat that open an HTTP client (the owner's answer to q1 of the D3 part two spec lifts the
ban for the embed and compact modules by name; ``tests/test_boundaries.py`` names both files).
It speaks to one loopback address (``config.loopback``; checked again here, so no connection is
ever made to another host), follows no redirect, and reads at most :data:`MAX_BODY` bytes of an
answer.

- ``GET /status``: the admission signal (``admission.read_admission``), under a short deadline.
  Any failure to read it is "do not send".
- ``POST /v1/embeddings``: ``{"model": "gemma2-embed", "input": <text>, "dimensions": 256,
  "prompt_name": "document"}`` with the key as ``Authorization: Bearer``. The model and the
  dimensions are design record Decision 10's; ``prompt_name`` is its "document prompt", named as
  the EmbeddingGemma checkpoint's prompt table names it (lobes-cli ``docs/embeddinggemma-2.md``;
  NOT VERIFIED against a live gateway). The answer must be one vector of 256 finite numbers.

No error raised here holds the message's text, the key, or the gateway's own answer.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import math
from dataclasses import dataclass

from culture_chat.embed.admission import Admission, read_admission

MODEL = "gemma2-embed"
DIMENSIONS = 256
PROMPT_NAME = "document"
STATUS_SECONDS = 1.0
EMBED_SECONDS = 30.0
MAX_BODY = 1024 * 1024


class GatewayError(Exception):
    """An embedding request failed. ``permanent``: the gateway refused this message (a 4xx other
    than 429), so it is not tried again; otherwise the program tries again later."""

    def __init__(self, why: str, permanent: bool = False):
        super().__init__(why)
        self.permanent = permanent


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes


class Gateway:
    def __init__(self, address: tuple[str, int], key: str):
        host, port = address
        if not ipaddress.ip_address(host).is_loopback:  # never a request to another host
            raise ValueError("the gateway is reached on loopback only")
        self._host, self._port, self._key = host, int(port), key

    def call(self, method: str, path: str, body: bytes | None, seconds: float) -> Answer:
        conn = http.client.HTTPConnection(self._host, self._port, timeout=seconds)
        try:
            headers = {"Accept": "application/json", "Authorization": f"Bearer {self._key}"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            data = response.read(MAX_BODY + 1)
            if len(data) > MAX_BODY:
                raise OSError("the gateway's answer is too large")
            return Answer(response.status, data)
        finally:
            conn.close()

    def admission(self) -> Admission:
        """The gateway's signal now; "do not send" when it cannot be read."""
        try:
            answer = self.call("GET", "/status", None, STATUS_SECONDS)
        except (OSError, http.client.HTTPException):
            return Admission(
                False,
                "the gateway's status could not be read (unreachable, "
                "refused, too slow or malformed)",
            )
        if answer.status != 200:
            return Admission(False, f"the gateway's status answered {answer.status}")
        return read_admission(answer.body)

    def embed(self, text: str) -> list[float]:
        """The vector of one text; :class:`GatewayError` (without the text) when it fails."""
        request = {
            "model": MODEL,
            "input": text,
            "dimensions": DIMENSIONS,
            "prompt_name": PROMPT_NAME,
        }
        try:
            answer = self.call(
                "POST", "/v1/embeddings", json.dumps(request).encode(), EMBED_SECONDS
            )
        except (OSError, http.client.HTTPException) as err:
            raise GatewayError(f"the gateway could not be reached: {type(err).__name__}") from None
        if answer.status != 200:
            permanent = 400 <= answer.status < 500 and answer.status != 429
            raise GatewayError(f"the gateway answered {answer.status}", permanent)
        return _vector(answer.body)


def _vector(body: bytes) -> list[float]:
    try:
        vector = json.loads(body)["data"][0]["embedding"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise GatewayError("the gateway's answer holds no embedding") from None
    good = isinstance(vector, list) and len(vector) == DIMENSIONS
    if not good or not all(_finite(value) for value in vector):
        raise GatewayError(f"the gateway's answer is not {DIMENSIONS} finite numbers")
    return [float(value) for value in vector]


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
