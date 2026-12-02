"""One connection, one request: read it (bounded, with a deadline), answer it, close.

A fault in one request answers 500 and never stops the program; a client that stops reading a
plain response is cut off after :data:`WRITE_DEADLINE`. At most :data:`MAX_CONNECTIONS`
connections are served at once; past it a connection is answered 503 and closed, so memory stays
bounded whatever the number of clients.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys

from culture_chat.web.app import App, Streaming
from culture_chat.web.httpio import HttpError, read_request
from culture_chat.web.response import Response, refusal

WRITE_DEADLINE = 30.0
MAX_CONNECTIONS = 512
_ERRORS = {
    400: "bad_request",
    405: "method_not_allowed",
    408: "timeout",
    413: "too_large",
    414: "too_large",
    431: "too_large",
    501: "not_implemented",
    505: "unsupported_version",
}


def log(line: str) -> None:
    print(f"culture-chat web: {line}", file=sys.stderr, flush=True)


class Server:
    def __init__(self, app: App):
        self.app = app
        self.open = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.open += 1
        try:
            if self.open > MAX_CONNECTIONS:
                await self._send(writer, refusal(503, "busy", "too many connections"))
                return
            await self._serve(reader, writer)
        except (ConnectionError, TimeoutError):
            pass
        except Exception as err:  # one request's fault never stops the program
            log(f"a request failed: {type(err).__name__}")
            with contextlib.suppress(Exception):
                await self._send(writer, refusal(500, "internal"))
        finally:
            self.open -= 1
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 5.0)
            except Exception:  # a client that reads nothing more: drop what is left
                writer.transport.abort()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await read_request(reader)
        except HttpError as err:
            response = refusal(err.status, _ERRORS.get(err.status, "bad_request"), err.detail)
            if err.status == 405:
                response.headers.append(("Allow", "GET, HEAD, POST"))
            await self._send(writer, response)
            return
        if request is None:
            return
        result = await self.app.dispatch(request)
        if isinstance(result, Streaming):
            writer.write(result.response.head())
            await asyncio.wait_for(writer.drain(), WRITE_DEADLINE)
            await result.run(writer)
            return
        await self._send(writer, result, head_only=request.method == "HEAD")

    async def _send(
        self, writer: asyncio.StreamWriter, response: Response, *, head_only: bool = False
    ) -> None:
        writer.write(response.encode(head_only=head_only))
        await asyncio.wait_for(writer.drain(), WRITE_DEADLINE)
