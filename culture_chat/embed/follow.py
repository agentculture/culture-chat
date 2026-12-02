"""The new messages of the rooms the account may read, read from the node a pass at a time.

Each pass opens a session at client protocol 2 as the embed account, asks the node which rooms
it may read (the ``rooms`` query: exactly the rooms its ``embed`` mark names), and replays each
room after the last position read from it, until the node says ``caught_up``. The node decides
what the account sees; this module never names a room itself. Positions are kept in memory: after
a restart every named room is read again from the start, and the messages that already have a
vector are skipped (``vectors.Vectors.known``).

At most ``room`` messages are taken per pass (the caller's free room in its queue); a room cut
short is read on from the last message taken, so nothing is skipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from culture_chat.query_client import QueryClient

POST = "message.post"
NODE_SECONDS = 30.0


@dataclass(frozen=True)
class Message:
    id: str
    room: str
    text: str = field(repr=False)  # never printed: it goes to the gateway and nowhere else


class Follower:
    def __init__(self, socket: Path, account: str, credential: str):
        self._socket, self._account, self._credential = socket, account, credential
        self.positions: dict[str, int] = {}

    def read(self, room: int) -> list[Message]:
        """Up to ``room`` new messages of the named rooms. Raises the client's errors
        (``NodeUnavailable``, ``ChatError``, ``TimeoutError``) when the node cannot be read."""
        found: list[Message] = []
        with QueryClient.connect(
            self._account, self._credential, socket_path=self._socket, timeout=NODE_SECONDS
        ) as client:
            for named in client.rooms():
                if len(found) >= room:
                    break
                self._read_room(client, named["id"], found, room)
        return found

    def _read_room(self, client: QueryClient, room_id: str, found: list[Message], room: int):
        after = self.positions.get(room_id, 0)
        head = client.subscribe([room_id], after=after)
        position = None
        for frame in client.drain():
            event = frame.get("event") or {}
            if event.get("room") != room_id or frame.get("position", 0) <= after:
                continue
            if len(found) >= room:
                position = after  # read on from the last message taken
                break
            after = frame["position"]
            text = (event.get("data") or {}).get("text")
            if event.get("type") == POST and isinstance(text, str) and text.strip():
                found.append(Message(event["id"], room_id, text))
        self.positions[room_id] = max(head, after) if position is None else position
