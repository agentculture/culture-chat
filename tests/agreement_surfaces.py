"""The three surfaces, each making the same attempts as the same identity (Ann, a person).

- :class:`WebSurface`: the web program's routes as a browser uses them, over its Unix socket
  (the pages and ``/api``), signed in as Ann through the proxy's login header.
- :class:`ClientSurface`: the Python client as Ann (``PersonClient``, a person's session opened
  by the web-marked account), the surface a simple tool uses.
- :class:`AgentSurface`: a personal agent, an agent account the operator gave Ann as its owner.

Every attempt answers an :class:`~tests.agreement_support.Outcome`, or ``None`` where the surface
has no way to make the attempt (``NOT_OFFERED`` says why). Page attempts end in a status, not
in the node's code: such a refusal carries ``PAGE_CODE``, which matches any code.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

from culture_chat.client import ChatError
from culture_chat.query_client import QueryClient
from culture_chat.web.pages.requests import _TEXTS as PAGE_TEXTS
from tests.agreement_support import (
    BOT,
    LIVE_ROOMS,
    PAGE_CODE,
    SENTINEL,
    Outcome,
    World,
    picked,
    refused,
)
from tests.page_support import form, markup, page
from tests.person_support import ANN, open_person
from tests.web_support import Resp, Stream, call, sign_in

EVENT = "event"
ROOM_PAGE = "/room?id="
THREADS_PAGE = "/threads?room="
#: The attempts a surface has no way to make, and why (never skipped without a name).
NOT_OFFERED = {
    ("web", "subscribe"): (
        "the page follows every room through one event stream per page (docs/web.md, 'The event "
        "stream'): there is no request that subscribes to one room; its delivery is compared"
    ),
}
_COUNT = re.compile(r"(\d+) members?")
_CODE_OF_TEXT = {text: code for code, text in PAGE_TEXTS.items()}


class Follower:
    """A surface following every room it has joined: read to a given event, then stop."""

    def __init__(self, read, close=None) -> None:
        self._read, self._close = read, close

    def until(self, last: str) -> set[str]:
        """The ids of the message events received up to and including ``last``."""
        seen: set[str] = set()
        while last not in seen:
            seen.add(self._read())
        return seen

    def close(self) -> None:
        if self._close:
            self._close()


class Surface:
    label = ""

    def __init__(self, w: World) -> None:
        self.w = w

    def rid(self, room: str) -> str:
        return self.w.ids[room]

    def text_of(self, event_id: str) -> str:
        return self.w.texts.get(event_id, event_id)

    def deliveries(self) -> dict[str, bool]:
        """Alice writes in each live room, then a sentinel; which of them reached this surface.

        Events reach one session in the order the node stores them, so a message stored before
        the sentinel and not seen by the time the sentinel arrives was not delivered: no timeout
        decides it.
        """
        follower = self.follow()
        try:
            sent = {r: self.w.alice.post(self.rid(r), f"live: {r}") for r in LIVE_ROOMS}
            last = self.w.alice.post(self.rid(LIVE_ROOMS[0]), SENTINEL)
            seen = follower.until(last)
        finally:
            follower.close()
        return {room: sent[room] in seen for room in LIVE_ROOMS}

    def follow(self) -> Follower:
        raise NotImplementedError


class NodeSurface(Surface):
    """What a person's session and a personal agent's share: the node's own client methods."""

    client: Any
    self_names: tuple[str, ...] = ()

    @staticmethod
    def _try(make) -> Outcome:
        """The outcome of ``make()`` (what it returns is the items), or the node's refusal."""
        try:
            return Outcome(True, "", make())
        except ChatError as err:
            return refused(err.code)

    def rooms(self) -> Outcome:
        found = self.client.rooms()
        return Outcome(True, "", frozenset((self.w.name_of(r["id"]), r["writable"]) for r in found))

    def join(self, room: str) -> Outcome:
        def ask() -> None:
            self.client.join(self.rid(room))

        return self._try(ask)

    def history(self, room: str) -> Outcome:
        """The room's top-level messages: what a replay on a subscribe returns."""
        rid = self.rid(room)

        def read() -> frozenset[str]:
            self.client.subscribe([rid], after=0)
            events = [f[EVENT] for f in self.client.drain()]
            return frozenset(
                e["data"]["text"]
                for e in events
                if e["type"] == "message.post" and e["room"] == rid and "thread" not in e["data"]
            )

        return self._try(read)

    def post(self, room: str) -> Outcome:
        def ask() -> None:
            self.client.post(self.rid(room), f"{self.label} says hello")

        return self._try(ask)

    def subscribe(self, room: str) -> Outcome:
        def ask() -> None:
            self.client.subscribe([self.rid(room)], after=0)
            self.client.drain()

        return self._try(ask)

    def members(self, room: str) -> Outcome:
        return self._try(
            lambda: sum(1 for m in self.client.members(self.rid(room)) if m["state"] == "joined")
        )

    def threads(self, room: str) -> Outcome:
        return self._try(
            lambda: frozenset(
                self.text_of(t["root"]) for t in self.client.threads(self.rid(room), started=True)
            )
        )

    def presence(self) -> Outcome:
        here = set()
        for item in self.client.presence():
            who = item["participant"]
            name = who.get("email") or who.get("id")
            if item["state"] != "offline" and name not in self.self_names:
                here.add(name)
        return Outcome(True, "", frozenset(here))

    def follow(self) -> Follower:
        self.client.subscribe(after=0)

        def read() -> str:
            return self.client.next_event(timeout=10.0)[EVENT]["id"]

        return Follower(read)


class ClientSurface(NodeSurface):
    label = "client"
    self_names = (ANN,)

    def __init__(self, w: World) -> None:
        super().__init__(w)
        self.client = open_person(w.node, ANN)

    def close(self) -> None:
        self.client.close()


class AgentSurface(NodeSurface):
    label = "agent"
    self_names = (BOT,)

    def __init__(self, w: World) -> None:
        super().__init__(w)
        self.client = QueryClient.connect(
            BOT, w.node.secrets[BOT], socket_path=w.node.socket, timeout=10.0
        )

    def close(self) -> None:
        self.client.close()


class WebSurface(Surface):
    label = "web"

    def __init__(self, w: World) -> None:
        super().__init__(w)
        self.cookie = sign_in(w.web, ANN)

    def close(self) -> None:
        """Nothing to close: each request is its own connection."""

    def _get(self, target: str) -> Resp:
        return page(self.w.web, target, ANN, self.cookie)

    def _api(self, method: str, target: str, body: dict | None = None) -> Resp:
        return call(self.w.web, method, target, ANN, self.cookie, body)

    @staticmethod
    def _refusal_of_page(resp: Resp) -> Outcome:
        """A refusal page: its text names the code (the program's own table), a 404 names none."""
        text = markup(resp).joined()
        code = next((c for t, c in _CODE_OF_TEXT.items() if t in text), PAGE_CODE)
        return refused(code)

    def rooms(self) -> Outcome:
        found = self._api("GET", "/api/rooms").json()["rooms"]
        return Outcome(True, "", frozenset((self.w.name_of(r["id"]), r["writable"]) for r in found))

    def join(self, room: str) -> Outcome:
        resp = form(self.w.web, "/join", ANN, self.cookie, {"room": self.rid(room)})
        return Outcome(True) if resp.status == 303 else self._refusal_of_page(resp)

    def _room(self, room: str) -> Resp:
        return self._get(ROOM_PAGE + quote(self.rid(room)))

    def history(self, room: str) -> Outcome:
        resp = self._room(room)
        if resp.status != 200:
            return self._refusal_of_page(resp)
        return Outcome(True, "", frozenset(picked(resp.body, "msg-text")["msg-text"]))

    def post(self, room: str) -> Outcome:
        resp = self._api("POST", "/api/messages", {"room": self.rid(room), "text": "web hello"})
        if resp.status == 200:
            return Outcome(True)
        return refused(resp.json()["error"])

    def subscribe(self, room: str) -> None:
        return None

    def members(self, room: str) -> Outcome:
        resp = self._room(room)
        if resp.status != 200:
            return self._refusal_of_page(resp)
        subtitle = " ".join(picked(resp.body, "sub")["sub"])
        return Outcome(True, "", int(_COUNT.search(subtitle).group(1)))

    def threads(self, room: str) -> Outcome:
        resp = self._get(THREADS_PAGE + quote(self.rid(room)))
        if resp.status != 200:
            return self._refusal_of_page(resp)
        return Outcome(True, "", frozenset(picked(resp.body, "thread-text")["thread-text"]))

    def presence(self) -> Outcome:
        resp = self._room(next(iter(self.w.ids)))
        names = picked(resp.body, "here-name")["here-name"]
        return Outcome(True, "", frozenset(n for n in names if n != "You"))

    def follow(self) -> Follower:
        stream = Stream(self.w.web, ANN, self.cookie)
        assert stream.head() == 200
        assert stream.next()[0] == "ready"

        def read() -> str:
            while True:
                name, data = stream.next()
                if name == "chat":
                    return json.loads(data)[EVENT]["id"]

        return Follower(read, stream.close)


SURFACES = {"web": WebSurface, "client": ClientSurface, "agent": AgentSurface}
