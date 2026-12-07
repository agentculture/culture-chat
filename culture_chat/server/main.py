"""Run one node in the foreground: key, store, ``node.start``, the Unix socket, sessions.

``culture-chat server run`` calls :func:`serve`. The node makes no model call and
opens no IRC connection; it listens only on its own Unix socket.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import signal
import socket
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from culture_chat.observe.files import NODE_FILE, Reporter
from culture_chat.protocol.framing import MAX_LINE
from culture_chat.server import access, peers
from culture_chat.server.access import Guests
from culture_chat.server.accounts import Accounts, AccountsFileError
from culture_chat.server.keys import NodeKey
from culture_chat.server.node import Node
from culture_chat.server.registry import Registry
from culture_chat.server.report import report_registry
from culture_chat.server.session import Session
from culture_chat.store import Store, StoredEvent
from culture_chat.store.projection import pkey


class ServerError(RuntimeError):
    """The node cannot start: another node holds the state, a socket is live, a bad key."""


@dataclass
class Config:
    node: str
    socket: Path
    state: Path
    listen: str | None = None  # links to other nodes: <ip>:<port>, off when None
    #: The chat database (people and grants), or ``None``: then no person is signed in.
    database: str | None = None
    #: Shorter registry timings for tests (``registry.settings``); the defaults otherwise.
    registry_settings: dict[str, float] | None = None

    @property
    def key_path(self) -> Path:
        return self.state / "node.key"

    @property
    def store_path(self) -> Path:
        return self.state / "node.db"

    @property
    def accounts_path(self) -> Path:
        return self.state / "accounts.json"


class Server:
    """The live node: its sessions, by participant, and the hooks the node calls."""

    def __init__(
        self,
        node: Node,
        accounts: Accounts,
        registry: Registry | None = None,
        guests: Guests | None = None,
    ):
        self.node = node
        self.accounts = accounts
        #: Rule 1's policy. Guests are off: no configuration passes one (``access.Guests``).
        self.guests = guests
        #: The copy of people and grants; ``None`` on a node with no database.
        self.registry = registry
        #: The node's links as a list (``peers.snapshot``), set once the links are up; ``None``
        #: while there are none. Read only, on the loop, for the ``peers`` query.
        self.links: Callable[[], list[dict[str, Any]]] | None = None
        #: The names of the nodes this node trusts (its trust list as last read), set with
        #: ``links``; ``None`` while there are no links. Read for a mention's check.
        self.trusted: Callable[[], list[str]] | None = None
        if registry is not None:
            registry.listeners.append(self.enforce_people)
        self.sessions: set[Session] = set()
        self.stopping = False
        #: ``False`` while the accounts file is usable; else the key (inode, mtime, size)
        #: of the version last reported as unusable (``None`` when it could not be stat'ed).
        self._unusable: tuple[int, int, int] | None | bool = False
        node.listeners.append(self._deliver)

    def _deliver(self, stored: StoredEvent) -> None:
        # A snapshot: offering to a session can end it, and ending it edits the set.
        for session in tuple(self.sessions):
            session.offer(stored)

    def joined(self, session: Session) -> None:
        self.sessions.add(session)

    def left(self, session: Session) -> None:
        """A session ended; when it was the participant's last, the node reports it offline."""
        if session not in self.sessions or self.stopping:
            return
        self.sessions.discard(session)
        who = session.participant
        if not any(s.participant == who for s in self.sessions):
            self._offline(who)

    def _offline(self, who: dict[str, Any]) -> None:
        last = self.node.store.presence(who)
        if last is not None and last["state"] != "offline":
            self.node.originate(
                "presence.update", self.node.as_sender, {"participant": who, "state": "offline"}
            )

    def still_active(self, agent: str) -> bool:
        """Whether a signed-in session of ``agent`` may go on (protocol: hello).

        ``False`` only when the accounts file, as it is now, says the account is not
        active. While the file cannot be read or is not valid, no session is closed
        because of it: the failure is logged once per change of the file, and the check
        resumes with the next valid version (protocol "The client protocol").
        """
        try:
            state = self.accounts.state(agent)
        except AccountsFileError as err:
            self.accounts_unusable(err)
            return True
        if self._unusable is not False:
            self._unusable = False
            _log("the accounts file is valid again; account states are enforced")
        return state == "active"

    def why_stop(self, session: Session) -> tuple[str, str] | None:
        """Why a signed-in session may not go on, as (code, detail); ``None`` when it may.

        Run for every frame and by the watchers. For a person it reads the web mark (one
        ``stat``, like the account's state) and the registry copy (no I/O), never Postgres.
        """
        if not self.still_active(session.agent):
            return "suspended", "the account is no longer active"
        email = session.person
        if email is None:
            if access.owner(session, session.agent) != session.owner:
                return "not_permitted", "the account's owner changed; sign in again"
            if access.marks_changed(session):
                return (
                    "not_permitted",
                    "the account's embed or compactor mark changed; sign in again",
                )
            return None
        try:
            web = self.accounts.is_web(session.agent)
        except AccountsFileError as err:  # as for the state: no session closed over it
            self.accounts_unusable(err)
            web = True
        if not web:
            return "not_permitted", "the account no longer carries the web mark"
        registry = self.registry
        if registry is None or registry.expired:
            return "unauthenticated", "the node could not read the registry of people in time"
        if not registry.approved(email):
            return "suspended", "the person is no longer approved"
        return None

    def enforce_people(self) -> None:
        """End every person session the registry copy no longer allows (on the loop)."""
        for session in tuple(self.sessions):
            if session.person is None:
                continue
            stop = self.why_stop(session)
            if stop is not None:
                _close(session, *stop)

    def accounts_unusable(self, err: AccountsFileError) -> None:
        """Log that the accounts file cannot be used, once per version of the file."""
        if self._unusable != err.key:  # False never equals a key, so the first is logged
            self._unusable = err.key
            _log(
                "cannot use the accounts file; no session is closed and no sign-in is "
                f"accepted until it is valid again: {err}"
            )

    async def enforce_accounts(self) -> None:
        """End the open session of every account no longer active, or no longer web-marked.

        Only the read of the file (which may be slow, and is parsed in full) runs in the
        executor, and it writes nothing shared (``Accounts.load``). Installing what it read
        in the shared cache, and every decision, which may write ``_unusable`` and the cache
        again, run here on the loop, like every other reader of them. No lock is needed, and
        the loop never waits for a thread that holds one.
        """
        loop = asyncio.get_running_loop()
        self.accounts.adopt(await loop.run_in_executor(None, self.accounts.load))
        for session in tuple(self.sessions):  # a snapshot: ending a session edits the set
            if session.participant is None:  # not signed in: it has no account yet
                continue
            stop = self.why_stop(session)
            if stop is not None:
                _close(session, *stop)

    async def watch_accounts(self, every: float = 0.5) -> None:
        """Check the accounts file when it changes; a state change must not wait for a frame."""
        seen: tuple[int, int] | None = None
        while True:
            try:
                info = os.stat(self.accounts.path)
                now: tuple[int, int] | None = (info.st_mtime_ns, info.st_size)
            except OSError:
                now = None
            if now != seen:
                seen = now
                await self.enforce_accounts()
            await asyncio.sleep(every)

    def stop(self) -> None:
        """Report every signed-in participant offline, then stop reacting to sessions ending."""
        for who in {pkey(s.participant): s.participant for s in self.sessions}.values():
            self._offline(who)
        self.stopping = True
        # A snapshot: ending a session edits the set.
        for session in tuple(self.sessions):
            session.end("the node is shutting down")
            session.writer.close()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await Session(self, reader, writer).run()


def _log(line: str) -> None:
    print(f"culture-chat: {line}", file=sys.stderr, flush=True)


def _close(session: Session, code: str, detail: str) -> None:
    session.error(code, detail)
    session.end(f"{code}: {detail}")
    session.writer.close()


def _registry(config: Config) -> Registry | None:
    """The registry copy when the node has a database; psycopg is loaded only then."""
    if not config.database:
        return None
    from culture_chat.db.registry import GrantWriter, RegistryReader

    return Registry(
        RegistryReader(config.database),
        write_grant=GrantWriter(config.database),
        **(config.registry_settings or {}),
    )


def _lock(state: Path) -> int:
    fd = os.open(state / "node.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise ServerError(f"another node is running on {state}") from None
    return fd


def _private_dir(path: Path) -> None:
    if not path.exists():
        path.mkdir(parents=True, mode=0o700)
    os.chmod(path, 0o700)


def _clear_socket(path: Path) -> None:
    """Remove a stale socket file; refuse when a node still answers on it."""
    if not path.exists() and not path.is_symlink():
        return
    if not stat.S_ISSOCK(path.lstat().st_mode):
        raise ServerError(f"{path} exists and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.connect(str(path))
    except OSError:
        path.unlink()
        return
    finally:
        probe.close()
    raise ServerError(f"a node is already listening on {path}")


async def _serve(config: Config, on_ready: Callable[[dict[str, Any]], None]) -> None:
    _private_dir(config.state)
    lock = _lock(config.state)
    try:
        try:
            key = NodeKey.load_or_create(config.key_path)
        except OSError as err:
            raise ServerError(f"cannot use the node key: {err}") from None
        _private_dir(config.socket.parent)
        _clear_socket(config.socket)
        store = Store(config.store_path, config.node)
        try:
            await _listen(config, Node(config.node, store, key), on_ready)
        finally:
            store.close()
    finally:
        os.close(lock)


async def _listen(config: Config, node: Node, on_ready: Callable[[dict[str, Any]], None]) -> None:
    node.start()
    registry = _registry(config)
    server = Server(node, Accounts(config.accounts_path), registry)
    old = os.umask(0o177)
    try:
        listener = await asyncio.start_unix_server(
            server.handle, path=str(config.socket), limit=MAX_LINE
        )
    finally:
        os.umask(old)
    os.chmod(config.socket, 0o600)
    links = await _start_links(config, node, listener)
    if links is not None:
        server.links = lambda: peers.snapshot(links)
        server.trusted = links.trusted_nodes
    stop = asyncio.Event()
    watcher = asyncio.create_task(server.watch_accounts())
    refresher = asyncio.create_task(registry.run()) if registry is not None else None
    reporter = Reporter(config.state, NODE_FILE)
    reporting = asyncio.create_task(report_registry(registry, reporter)) if registry else None
    if registry is None:  # no database: a report left by an earlier run with one is not true now
        (config.state / NODE_FILE).unlink(missing_ok=True)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        on_ready(
            {
                "node": node.name,
                "epoch": node.epoch,
                "socket": str(config.socket),
                "public_key": node.key.public_b64,
                **(links.info() if links else {}),
            }
        )
        await stop.wait()
    finally:
        watcher.cancel()
        if refresher is not None:
            refresher.cancel()
        if reporting is not None:
            reporting.cancel()
            reporter.stop()
        if registry is not None:
            registry.close()
        listener.close()
        server.stop()
        if links is not None:
            await links.stop()
        await asyncio.wait_for(listener.wait_closed(), 5)
        try:
            config.socket.unlink()
        except FileNotFoundError:
            pass


async def _start_links(config: Config, node: Node, listener: asyncio.Server) -> Any:
    """Links to other nodes (:mod:`culture_chat.federation`), or ``None`` when not configured."""
    from culture_chat.federation import mesh

    try:
        return await mesh.start(node, config.state, config.key_path, config.listen)
    except (OSError, ValueError) as err:
        listener.close()
        config.socket.unlink(missing_ok=True)
        raise ServerError(f"cannot start the links to other nodes: {err}") from None


def serve(config: Config, on_ready: Callable[[dict[str, Any]], None]) -> None:
    """Run the node until SIGTERM or SIGINT. Raises :class:`ServerError` when it cannot start."""
    asyncio.run(_serve(config, on_ready))
