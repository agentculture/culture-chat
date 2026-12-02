"""The model gateway's chat API, as the compact program uses it: its status and one compression.

With ``culture_chat/embed/gateway.py`` the only modules of culture-chat that open an HTTP client:
the owner's answer to q1 of the D3 part two spec lifts the ban for the embed and compact modules
by name (``tests/test_boundaries.py`` names both files). It is the embed program's client
(:class:`~culture_chat.embed.gateway.Gateway`: one loopback address, checked again before any
connection, no redirect followed, at most 1 MiB of an answer read, the admission signal read
the same way) with one more request:

- ``POST /v1/chat/completions``: ``{"model": <the configured chat model>, "messages": [{"role":
  "system", "content": <the instructions>}, {"role": "user", "content": <the stretch>}],
  "max_tokens": 2048, "temperature": 0.2, "stream": false}`` with the key as ``Authorization:
  Bearer``. The answer's ``choices[0].message.content`` is the compressed text. The route and
  the shape are the OpenAI-compatible ones the gateway's ``/v1/embeddings`` follows; NOT VERIFIED
  against a live gateway (design record Decision 11 names "the gateway's chat model" only).

No error raised here holds a message's text, the key, or the gateway's own answer.
"""

from __future__ import annotations

import http.client
import json

from culture_chat.embed.gateway import Gateway, GatewayError

CHAT_PATH = "/v1/chat/completions"
CHAT_SECONDS = 120.0
MAX_TOKENS = 2048
#: The most characters a compaction's text holds (``contract/room.compaction.json``).
MAX_TEXT = 16000


class ChatGateway(Gateway):
    def compress(self, model: str, instructions: str, stretch: str) -> str:
        """The text ``stretch`` was compressed to; :class:`GatewayError` (without any text) when
        the request fails or the answer holds no text."""
        request = {
            "model": model,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": stretch},
            ],
            "max_tokens": MAX_TOKENS,
            "temperature": 0.2,
            "stream": False,
        }
        try:
            answer = self.call("POST", CHAT_PATH, json.dumps(request).encode(), CHAT_SECONDS)
        except (OSError, http.client.HTTPException) as err:
            raise GatewayError(f"the gateway could not be reached: {type(err).__name__}") from None
        if answer.status != 200:
            permanent = 400 <= answer.status < 500 and answer.status != 429
            raise GatewayError(f"the gateway answered {answer.status}", permanent)
        return _content(answer.body)


def _content(body: bytes) -> str:
    try:
        text = json.loads(body)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise GatewayError("the gateway's answer holds no text") from None
    if not isinstance(text, str) or not text.strip():
        raise GatewayError("the gateway's answer holds no text")
    return text.strip()[:MAX_TEXT]
