"""One identity, three surfaces: the world the agreement test runs in, and the shared shapes.

A world is a node with a database, a web program, and an agent (alice) who made four rooms and
wrote in them. Ann (a person) holds a ``write`` grant for one, a ``read`` grant for a second and
none for a third; a fourth id names no room. Ann's personal agent is owned by her. Each surface
runs in a world of its own, so no surface finds the membership or the messages another made; the
ids differ from world to world, so every outcome is stated in names and texts, never in ids.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, NamedTuple

from tests.person_support import ANN, add_person, agent, grant, open_person
from tests.web_support import web_on_node

BOT = "thor-annbot"
BEN = "thor-bob"
WRITE, READ, HIDDEN, GHOST, KEEP = "write", "read", "hidden", "ghost", "keep"
#: The four rooms every surface attempts, in the order the report lists them.
ROOMS = (WRITE, READ, HIDDEN, GHOST)
#: The attempts made at each room, in the order they are made (joining comes first: a room is
#: followed by being a member of it, and a reader's history and delivery need that).
PER_ROOM = ("join", "history", "post", "subscribe", "members", "threads")
#: The rooms a new message is sent into while each surface follows (the ghost has no way in).
LIVE_ROOMS = (WRITE, READ, HIDDEN)
#: A refusal the surface shows as a page: it has a status, never the node's code.
PAGE_CODE = "(page)"
ANY = "(any)"
SENTINEL = "live: sentinel"


class Outcome(NamedTuple):
    """What an attempt came to: allowed or refused, the refusal's code, and what it returned."""

    ok: bool
    code: str = ""
    items: Any = None


def refused(code: str) -> Outcome:
    return Outcome(False, code)


@dataclass
class World:
    node: Any
    web: Any
    alice: Any
    bob: Any
    ids: dict[str, str] = field(default_factory=dict)  # room name -> id
    texts: dict[str, str] = field(default_factory=dict)  # event id -> its text

    def name_of(self, room_id: str) -> str:
        return next((n for n, i in self.ids.items() if i == room_id), room_id)


def _seed(w: World, name: str) -> None:
    """A root, a reply in its thread and a plain message in the room, written by alice."""
    room = w.ids[name]
    root = w.alice.post(room, f"{name} root")
    reply = w.alice.post(room, f"{name} reply", thread=root)
    plain = w.alice.post(room, f"{name} plain")
    w.texts.update({root: f"{name} root", reply: f"{name} reply", plain: f"{name} plain"})


def _build(w: World, conn, keep: bool) -> None:
    names = (WRITE, READ, HIDDEN) + ((KEEP,) if keep else ())
    for name in names:
        w.ids[name] = w.alice.create_room(f"agree-{name}")
        w.alice.join(w.ids[name])
        _seed(w, name)
    w.ids[GHOST] = w.alice.post(w.ids[HIDDEN], "an id that names no room")
    w.bob.join(w.ids[HIDDEN])
    w.alice.set_presence("online")
    w.bob.set_presence("online")  # shares only the hidden room with alice: Ann never sees it
    grant(conn, ANN, w.ids[WRITE], WRITE)
    grant(conn, ANN, w.ids[READ], READ)
    if keep:
        grant(conn, ANN, w.ids[KEEP], WRITE)
    with open_person(w.node, ANN):  # a sign-in waits for a read of the registry after it
        pass


@contextmanager
def world(conn, dsn: str, *, keep: bool = False) -> Iterator[World]:
    """A node, a web program, and the rooms and grants above; Ann and her agent in the registry.

    With ``keep`` there is a fourth room Ann may write in, which a revocation test uses as the
    barrier that tells a delivered message from one that is not delivered.
    """
    add_person(conn, ANN)
    try:
        with web_on_node(dsn, agents=(BOT,), owners={BOT: ANN}) as (node, web, _):
            alice, bob = agent(node), agent(node, BEN)
            with alice, bob:
                w = World(node, web, alice, bob)
                _build(w, conn, keep)
                yield w
    finally:
        conn.execute("DELETE FROM grants WHERE email = %s", (ANN,))
        conn.execute("DELETE FROM people WHERE email = %s", (ANN,))


# -- reading a page as a browser parses it -------------------------------------------


class Picked(HTMLParser):
    """The texts of the elements a page marks with these classes (class name -> texts)."""

    def __init__(self, classes: tuple[str, ...]) -> None:
        super().__init__(convert_charrefs=True)
        self.classes = classes
        self.found: dict[str, list[str]] = {c: [] for c in classes}
        self._open: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        marked = (dict(attrs).get("class") or "").split()
        for name in self.classes:
            if name in marked and self._open is None:
                self._open, self._text = name, []

    def handle_data(self, data):
        if self._open is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if self._open is not None and tag in ("div", "span", "p"):
            self.found[self._open].append("".join(self._text).strip())
            self._open = None


def picked(body: bytes, *classes: str) -> dict[str, list[str]]:
    parser = Picked(classes)
    parser.feed(body.decode("utf-8"))
    parser.close()
    return parser.found
