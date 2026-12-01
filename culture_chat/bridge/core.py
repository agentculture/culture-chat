"""The bridge's client of the culture-agents core: control API 4.0 over its Unix socket.

It follows the transport, version and error rules of culture-agents'
``contract/README.md``, as that repository's own CLI does
(``culture_agents/cli/_client.py``):

- the socket is ``$CULTURE_AGENTS_SOCKET``, else
  ``$XDG_RUNTIME_DIR/culture-agents/core.sock``, else
  ``${XDG_STATE_HOME:-$HOME/.local/state}/culture-agents/core.sock``;
- ``GET /v1/version`` first, refusing a core of another MAJOR or a lower MINOR and serving
  one of the same MAJOR with an equal or newer MINOR (see :func:`version_problem`);
- ``Agents-Api-Version: 4.0`` on every request;
- every request is checked against its schema before it is sent, and every answer
  after it is read; an answer that does not validate is ``internal`` and is never
  used (``culture_chat.bridge.contract``).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from culture_chat.bridge import contract
from culture_chat.bridge.unixhttp import HttpError, TooLarge, request

VERSION_HEADER = "Agents-Api-Version"
DEFAULT_TIMEOUT = 10.0


class CoreError(Exception):
    """A refusal: ``code`` is a control API error code, or one of the bridge's own:
    ``unavailable`` (no answer, or a malformed one), ``internal`` (an answer that does not
    validate) and ``too_large`` (an answer over the size cap; the core is there)."""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.detail = code, message, detail or {}


def socket_path(env: Mapping[str, str] | None = None) -> Path:
    e = os.environ if env is None else env
    if e.get("CULTURE_AGENTS_SOCKET"):
        return Path(e["CULTURE_AGENTS_SOCKET"])
    if e.get("XDG_RUNTIME_DIR", "").startswith("/"):
        return Path(e["XDG_RUNTIME_DIR"]) / "culture-agents" / "core.sock"
    state = e.get("XDG_STATE_HOME", "")
    if not state.startswith("/"):
        state = os.path.join(e.get("HOME") or os.path.expanduser("~"), ".local", "state")
    return Path(state) / "culture-agents" / "core.sock"


def version_problem(server: str, client: str = contract.API_VERSION) -> str | None:
    """Why the bridge refuses a core that reports ``server``, or ``None`` when it serves it.

    The bridge serves a core of its own MAJOR whose MINOR is equal to or newer than its
    own; it refuses another MAJOR and an older MINOR. This is the contract's rule
    (a client at ``C.x`` and a core at ``S.y`` are compatible when ``C == S`` and
    ``y >= x``), and the contract makes a new field in a response a MAJOR change, so
    within one MAJOR the answers the bridge reads keep their 4.0 shapes. That is the
    contract's promise; the core does not enforce it, and on the routes the bridge
    calls the core reads the bridge's ``Agents-Api-Version`` header only to refuse an
    incompatible client, never to shape an answer. What holds the promise up here: the
    bridge still validates every answer strictly against its vendored 4.0 schemas,
    unchanged, so a core that breaks it is refused on that answer (``internal``),
    exactly as before; and for 4.1 the vendored files were compared with the 4.1
    contract and differ in one description text only (``agents_contract/README.md``).
    """
    found = re.fullmatch(r"(\d+)\.(\d+)", server or "")
    if not found:
        return f"the core reports an unreadable API version {server!r}"
    c_major, c_minor = (int(x) for x in client.split("."))
    s_major, s_minor = int(found.group(1)), int(found.group(2))
    ours = f"the bridge speaks control API {client}"
    if s_major != c_major:
        return f"{ours}, the core speaks {server} (another major version)"
    if s_minor < c_minor:
        return f"{ours}, the core speaks {server}, which is older than {client}"
    return None


def compatible(server: str, client: str = contract.API_VERSION) -> bool:
    return version_problem(server, client) is None


class CoreClient:
    def __init__(self, path: str | Path | None = None, timeout: float = DEFAULT_TIMEOUT):
        self.path = str(path or socket_path())
        self.timeout = timeout
        self._version: dict[str, Any] | None = None

    def _call(self, method: str, route: str, shape: str, body: Any = None) -> Any:
        headers = {VERSION_HEADER: contract.API_VERSION, "Accept": "application/json"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            status, _, raw = request(
                self.path, method, route, body=payload, headers=headers, timeout=self.timeout
            )
        except TooLarge as err:
            raise CoreError(
                "too_large", f"the core's answer to {route} is too large: {err}"
            ) from None
        except HttpError as err:
            self._version = None  # lost: read the version again once the core is back
            raise CoreError("unavailable", f"cannot reach the core at {self.path}: {err}") from None
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = None
        if not 200 <= status < 300:
            raise _refusal(status, parsed)
        wrong = contract.problems(shape, parsed)
        if wrong:
            self._version = None  # perhaps another core now: read its version again
            raise CoreError("internal", f"the core sent an invalid {shape}: {wrong[0]}")
        return parsed

    def _send(self, method: str, route: str, shape: str, body: dict, request_shape: str) -> Any:
        wrong = contract.problems(request_shape, body)
        if wrong:  # never send what the contract refuses
            raise CoreError("invalid", f"the bridge built an invalid {request_shape}: {wrong[0]}")
        self.version()
        return self._call(method, route, shape, body)

    # -- version ----------------------------------------------------------------

    def version(self) -> dict[str, Any]:
        """``GET /v1/version``; refuse an incompatible core.

        Read once per client, and again after the core was lost (no answer) or sent an
        answer that did not validate: another core may be answering by then.
        """
        if self._version is None:
            info = self._call("GET", "/v1/version", "version")
            problem = version_problem(info["api_version"])
            if problem:
                raise CoreError("incompatible_version", problem)
            self._version = info
        return self._version

    @property
    def node(self) -> str:
        return str(self.version()["node"])

    # -- routes -----------------------------------------------------------------

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._send("POST", "/v1/runs", "submit_response", body, "submit_request")

    def run(self, run_id: str) -> dict[str, Any]:
        self.version()
        return self._call("GET", f"/v1/runs/{quote(run_id, safe='')}", "run")

    def events(self, run_id: str, after: int = 0, limit: int = 500) -> dict[str, Any]:
        self.version()
        query = urlencode({"after": after, "limit": limit})
        return self._call("GET", f"/v1/runs/{quote(run_id, safe='')}/events?{query}", "event_page")

    def answer(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        route = f"/v1/runs/{quote(run_id, safe='')}/answer"
        return self._send("POST", route, "accepted_response", body, "answer_request")


def _refusal(status: int, body: Any) -> CoreError:
    wrong = contract.problems("error", body)
    if wrong:
        return CoreError("internal", f"the core answered HTTP {status} with no valid error body")
    err = body["error"]
    extra = {k: v for k, v in err.items() if k not in ("code", "message")}
    return CoreError(err["code"], err["message"], extra)
