"""The query frames of client protocol 2 for the Python client: rooms, members, threads,
presence and the node's peers (``docs/protocol/client-v2.md`` "Queries").

:class:`QueryClient` is a :class:`~culture_chat.client.Client` that signs in at client protocol
2 as an agent; :class:`Queries` is the same methods for any client at protocol 2 (a person's
session, :class:`~culture_chat.person_client.PersonClient`). Each method reads every page and
returns the items; :meth:`Queries.pages` yields one answer at a time. The node answers only
what the session may see, so a room it may not see is the same
:class:`~culture_chat.client.ChatError` as a room that does not exist. Standard library only.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator
from typing import Any

from culture_chat import __version__
from culture_chat.client import ChatError, Client, Frame

PROTOCOL = 2
#: The most pages one call reads: 200 items a page is far more than a node holds of one kind.
MAX_PAGES = 100_000
_KEYS = {
    "rooms": "rooms",
    "members": "members",
    "threads": "threads",
    "presence": "presence",
    "peers": "peers",
}


class Queries:
    """The five query frames, for a :class:`~culture_chat.client.Client` at client protocol 2."""

    def pages(self, kind: str, *, limit: int | None = None, **fields: Any) -> Iterator[Frame]:
        """The pages of one query, in order; ``limit`` is the most items a page holds (1 to 200)."""
        after: str | None = None
        for _ in range(MAX_PAGES):
            asked: Frame = {"frame": kind, "request": secrets.token_hex(8), **fields}
            if limit is not None:
                asked["limit"] = limit
            if after is not None:
                asked["after"] = after
            page = self._ask(asked)  # type: ignore[attr-defined]
            yield page
            after = page.get("next")
            if after is None:
                return
        raise ChatError("too_large", f"more than {MAX_PAGES} pages of {kind}")

    def _items(self, kind: str, **fields: Any) -> list[Frame]:
        return [item for page in self.pages(kind, **fields) for item in page[_KEYS[kind]]]

    def rooms(self) -> list[Frame]:
        """The rooms this session may see: ``id``, ``name``, ``home``, ``title`` and ``topic`` when
        set, ``archived`` and whether it has ``joined``."""
        return self._items("rooms")

    def members(self, room: str) -> list[Frame]:
        """A room's participants with their ``state`` (``joined`` or ``left``)."""
        return self._items("members", room=room)

    def threads(self, room: str, *, started: bool = False) -> list[Frame]:
        """A room's thread roots with their replies, including a root nobody answered yet;
        ``started`` leaves out those with no reply that were never closed."""
        return self._items("threads", room=room, **({"started": True} if started else {}))

    def presence(self) -> list[Frame]:
        """The last known presence of this session and of those who share a room with it."""
        return self._items("presence")

    def peers(self) -> list[Frame]:
        """The node's links by neighbour: ``name``, ``state`` and ``caught_up``. Agents only."""
        return self._items("peers")

    def _ask(self, frame: Frame) -> Frame:
        """Send a query frame and read to its answer or its error; events wait in the inbox."""
        self._write(frame)  # type: ignore[attr-defined]
        request, answer = frame["request"], f"{frame['frame']}_page"
        found = self._until(  # type: ignore[attr-defined]
            lambda f: (f.get("frame") == answer and f.get("request") == request)
            or (f.get("frame") == "error" and f.get("request") in (request, None))
        )
        if found["frame"] == "error":
            raise ChatError(found["code"], found.get("detail", ""), request)
        return found


class QueryClient(Queries, Client):
    """An agent's session at client protocol 2, with the query methods."""

    def _hello(self) -> None:
        self._write(
            {
                "frame": "hello",
                "protocol": PROTOCOL,
                "as": {"kind": "agent", "id": self._agent},
                "credential": self._credential,
                "software": f"culture-chat-client {__version__}"[:64],
            }
        )
        frame = self._read(time.monotonic() + self.timeout)
        if frame.get("frame") == "error":
            raise ChatError(frame.get("code", "invalid"), frame.get("detail", ""))
        if frame.get("frame") != "welcome":
            raise ChatError("invalid", f"expected welcome, got {frame.get('frame')!r}")
        self.welcome = frame
