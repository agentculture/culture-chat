"""Wire-level helpers for the five query frames: raw frames on a client protocol 2 session.

These write the frames of ``contract/client.json`` themselves, so the tests of the node do not
depend on the Python client's query methods (``culture_chat/query_client.py``, tested apart).
"""

from __future__ import annotations

import time
from typing import Any

from culture_chat import __version__
from culture_chat.client import ChatError, Client
from tests.server_support import Node

ANSWER = {
    "rooms": "rooms_page",
    "members": "members_page",
    "threads": "threads_page",
    "presence": "presence_page",
    "peers": "peers_page",
}
KEY = {"rooms": "rooms", "members": "members", "threads": "threads", "presence": "presence"}
KEY["peers"] = "peers"


class AgentV2(Client):
    """An agent's session at client protocol 2 (no person), as the web program's own account."""

    def _hello(self) -> None:
        self._write(
            {
                "frame": "hello",
                "protocol": 2,
                "as": {"kind": "agent", "id": self._agent},
                "credential": self._credential,
                "software": f"culture-chat-test {__version__}"[:64],
            }
        )
        frame = self._read(time.monotonic() + self.timeout)
        if frame.get("frame") != "welcome":
            raise ChatError(frame.get("code", "invalid"), frame.get("detail", ""))
        self.welcome = frame


def agent_v2(node: Node, name: str = "thor-alice") -> AgentV2:
    return AgentV2.connect(name, node.secrets[name], socket_path=node.socket, timeout=10.0)


def ask(client: Client, kind: str, **fields: Any) -> dict[str, Any]:
    """Send one query frame and return its answer; an error frame is raised as ChatError."""
    client._write({"frame": kind, **fields})
    wanted = ANSWER[kind]
    answer = client._until(lambda f: f.get("frame") in (wanted, "error"))
    if answer["frame"] == "error":
        raise ChatError(answer["code"], answer.get("detail", ""), answer.get("request"))
    return answer


def error_of(client: Client, kind: str, **fields: Any) -> dict[str, Any]:
    """The error frame a query is refused with."""
    client._write({"frame": kind, **fields})
    return client._until(lambda f: f.get("frame") == "error")


def pages(client: Client, kind: str, **fields: Any) -> list[dict[str, Any]]:
    """Every page of an answer, in order."""
    found, after = [], None
    while True:
        asked = dict(fields, **({"after": after} if after else {}))
        page = ask(client, kind, **asked)
        found.append(page)
        after = page.get("next")
        if after is None:
            return found


def items(client: Client, kind: str, **fields: Any) -> list[dict[str, Any]]:
    return [item for page in pages(client, kind, **fields) for item in page[KEY[kind]]]
