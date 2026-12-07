"""A node with a database, people and grants in it, and a TCP proxy that can hold or stop Postgres.

The node reads people and grants from the worker's test database (``pg_dsn``); a test writes
them with ``pg_conn``. :class:`PgProxy` stands between the node and Postgres so a test can hold
every call (each chunk the node sends waits before it is passed on) or stop the database as
the node sees it (the listener closes and every open connection is cut), without touching the
server the rest of the suite uses.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from culture_chat.client import Client
from culture_chat.person_client import PersonClient
from tests.server_support import Node, running_node

WEB = "thor-web"
ANN = "ann@example.com"
BEN = "ben@example.com"


def add_person(conn, email: str, state: str = "approved", rooms: tuple[str, ...] = ()) -> None:
    conn.execute("INSERT INTO people (email, state) VALUES (%s, %s)", (email, state))
    for room in rooms:
        grant(conn, email, room)


def grant(conn, email: str, room: str, level: str | None = None) -> None:
    """A grant; with no ``level`` the column's default (``write``) applies."""
    if level is None:
        conn.execute("INSERT INTO grants (email, room) VALUES (%s, %s)", (email, room))
    else:
        conn.execute(
            "INSERT INTO grants (email, room, level) VALUES (%s, %s, %s)", (email, room, level)
        )


def set_level(conn, email: str, room: str, level: str) -> None:
    conn.execute(
        "UPDATE grants SET level = %s WHERE email = %s AND room = %s", (level, email, room)
    )


def revoke(conn, email: str, room: str) -> None:
    conn.execute("DELETE FROM grants WHERE email = %s AND room = %s", (email, room))


def set_state(conn, email: str, state: str) -> None:
    conn.execute("UPDATE people SET state = %s WHERE email = %s", (state, email))


@contextmanager
def person_node(
    dsn: str | None,
    agents: tuple[str, ...] = ("thor-alice", "thor-bob", WEB),
    webs: tuple[str, ...] = (WEB,),
    env: dict[str, str] | None = None,
    owners: dict[str, str] | None = None,
) -> Iterator[Node]:
    """A node whose database is ``dsn`` (none when ``None``), with a web-marked account.

    ``owners`` makes an account the personal agent of a person (``accounts owner``).
    """
    full = dict(env or {})
    if dsn is not None:
        full["CULTURE_CHAT_PG_DSN"] = dsn
    with running_node(agents=agents, webs=webs, env=full, owners=owners) as node:
        yield node


def open_person(node: Node, email: str, account: str = WEB, timeout: float = 10.0) -> PersonClient:
    return PersonClient.connect_person(
        account,
        node.secrets[account],
        email,
        proof="private_network",
        socket_path=node.socket,
        timeout=timeout,
    )


def agent(node: Node, name: str = "thor-alice") -> Client:
    return Client.connect(name, node.secrets[name], socket_path=node.socket, timeout=10.0)


def room_with(node: Node, name: str = "general") -> tuple[Client, str]:
    """An agent's session and a room it created and joined."""
    alice = agent(node)
    room = alice.create_room(name)
    alice.join(room)
    return alice, room


def received_before_barrier(person: Client, wanted: str) -> bool:
    """Whether the event ``wanted`` reached ``person`` before its own barrier event.

    The person sets its own presence and reads until that event comes back. The node delivers
    to one session in the order it stores events, so an event stored before the barrier that
    the node meant to deliver has arrived by then. No timeout decides the answer.
    """
    barrier = person.set_presence("online")
    seen = False
    while True:
        frame = person.next_event(timeout=10.0)
        seen = seen or frame["event"]["id"] == wanted
        if frame["event"]["id"] == barrier:
            return seen


class PgProxy:
    """A TCP proxy to Postgres on 127.0.0.1 that can hold each chunk or stop answering."""

    def __init__(self, host: str, port: int):
        self.upstream = (host, port)
        self.hold = 0.0
        self.held = 0  # how many chunks from the node were held
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._open: list[socket.socket] = []
        self._lock = threading.Lock()
        self._stopped = False
        threading.Thread(target=self._accept, daemon=True).start()

    def dsn(self, dsn: str) -> str:
        from psycopg.conninfo import make_conninfo

        return make_conninfo(dsn, host="127.0.0.1", port=str(self.port))

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self._listener.accept()
            except OSError:
                return
            try:
                far = socket.create_connection(self.upstream, timeout=5)
            except OSError:
                near.close()
                continue
            far.settimeout(None)
            with self._lock:
                if self._stopped:
                    near.close()
                    far.close()
                    return
                self._open += [near, far]
            threading.Thread(target=self._pump, args=(near, far, True), daemon=True).start()
            threading.Thread(target=self._pump, args=(far, near, False), daemon=True).start()

    def _pump(self, src: socket.socket, dst: socket.socket, from_node: bool) -> None:
        try:
            while True:
                chunk = src.recv(65536)
                if not chunk:
                    break
                if from_node and self.hold:
                    self.held += 1
                    time.sleep(self.hold)  # the hold under test, not a wait for the test
                dst.sendall(chunk)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def back(self) -> None:
        """Postgres answers again, at the same address (after :meth:`stop`)."""
        with self._lock:
            self._stopped = False
            self._listener = socket.create_server(("127.0.0.1", self.port))
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        """Postgres as the node sees it is gone: nothing listens, every connection is cut."""
        with self._lock:
            self._stopped = True
            try:  # wakes the thread waiting in accept(), so the port is free for back()
                self._listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._listener.close()
            for s in self._open:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                s.close()
            self._open.clear()


def upstream_of(dsn: str) -> tuple[str, int]:
    from psycopg.conninfo import conninfo_to_dict

    info = conninfo_to_dict(dsn)
    return str(info.get("host") or "127.0.0.1"), int(info.get("port") or 5432)
