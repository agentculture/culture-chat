"""``culture-chat web``: start the program, serve until SIGTERM or SIGINT, then stop cleanly.

The program needs:

- its socket (``--listen-unix``), made by ``listen.py``;
- its configuration (``config.py``); with no proof on it serves only ``/health`` and refuses
  every personal route, and needs neither the database nor the account;
- with the proof on: the web-marked account and its secret (``CULTURE_CHAT_AGENT``,
  ``CULTURE_CHAT_CREDENTIAL``), the node's socket, and the database (``CULTURE_CHAT_PG_DSN``, a
  login role of ``<database>_web``) for its sessions and the vectors a drawing reads. The
  database is checked at start (a schema this release does not know is refused, and so is a
  role that is more than a login of ``<database>_web``: ``connect.check_program_role``); the node is
  not, since it may start later: each person's session is opened on first use.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from culture_chat.web.app import App
from culture_chat.web.compaction import Compaction
from culture_chat.web.config import WebConfig
from culture_chat.web.listen import open_listener
from culture_chat.web.people import People
from culture_chat.web.server import Server, log

SWEEP_EVERY = 3600.0  # seconds between two sweeps of expired sessions
REAP_EVERY = 60.0  # seconds between two looks for idle node sessions


#: Seconds between two tries of a database that is not ready yet.
DATABASE_RETRY = 1.0


class StartError(Exception):
    """The program cannot start; the message says why (no secret in it)."""


@dataclass
class Settings:
    listen: Path
    config: WebConfig
    node_socket: Path
    account: str = ""
    credential: str = ""
    dsn: str | None = None
    #: The node's state directory: the compact program's budgets and asks (``compaction.py``),
    #: and the embed program's model (``embed.json``), whose vectors the drawing reads.
    state: Path | None = None
    #: The one group whose members may reach the socket too (``listen.py``); None: nobody else.
    proxy_gid: int | None = None
    #: Seconds to wait at start for a database that is not ready yet (0: fail at once).
    database_wait: float = 0.0


def _open_sessions(settings: Settings) -> Any:
    """The sessions' store; waits up to ``settings.database_wait`` seconds for a database
    that is not ready yet (it does not answer, or the node is still migrating it)."""
    if not settings.dsn:
        raise StartError("sign-in is on and CULTURE_CHAT_PG_DSN is not set (web.env)")
    from culture_chat.db import DatabaseError, NotReady
    from culture_chat.web.sessions import Sessions

    deadline = time.monotonic() + settings.database_wait
    while True:
        try:
            return Sessions.open(settings.dsn)
        except NotReady as err:
            if time.monotonic() >= deadline:
                raise StartError(str(err)) from None
            log(f"the database is not ready ({type(err).__name__}); trying again")
            time.sleep(DATABASE_RETRY)
        except DatabaseError as err:
            raise StartError(str(err)) from None


async def _every(seconds: float, work: Callable[[], Any]) -> None:
    while True:
        await asyncio.sleep(seconds)
        try:
            await work()
        except Exception as err:  # a failed sweep is tried again at the next turn
            log(f"housekeeping failed: {type(err).__name__}")


async def serve(settings: Settings, on_ready: Callable[[dict[str, Any]], None]) -> None:
    people = sessions = None
    if settings.config.sign_in_on:
        if not settings.account or not settings.credential:
            raise StartError(
                "sign-in is on and the web account is not set: CULTURE_CHAT_AGENT and "
                "CULTURE_CHAT_CREDENTIAL (web.env)"
            )
        sessions = await asyncio.to_thread(_open_sessions, settings)
        people = People(settings.node_socket, settings.account, settings.credential)
    tasks: list[asyncio.Task] = []
    try:
        compaction = Compaction(settings.state) if settings.state is not None else None
        embed_config = settings.state / "embed.json" if settings.state is not None else None
        server = Server(App(settings.config, people, sessions, compaction, embed_config))
        try:
            listener = await open_listener(settings.listen, server.handle, settings.proxy_gid)
        except Exception as err:
            raise StartError(str(err)) from None
        if sessions is not None and people is not None:
            tasks = [
                asyncio.create_task(_every(SWEEP_EVERY, sessions.sweep)),
                asyncio.create_task(_every(REAP_EVERY, people.reap)),
            ]
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        on_ready(
            {
                "listen": str(settings.listen),
                "public_name": settings.config.public_name,
                "proof": settings.config.proof,
            }
        )
        try:
            await stop.wait()
        finally:
            listener.close()
            with contextlib.suppress(FileNotFoundError):
                settings.listen.unlink()
    finally:
        for task in tasks:
            task.cancel()
        if people is not None:
            await people.close()
        if sessions is not None:
            sessions.close()


def run(settings: Settings, on_ready: Callable[[dict[str, Any]], None]) -> None:
    asyncio.run(serve(settings, on_ready))
