"""A node run in this test process, for what no configuration of a real node can reach.

Guests are off in this delivery: no variable, flag or file turns them on, so the guest
rule is tested on a :class:`~culture_chat.server.main.Server` built here with a guest
policy. Everything else is the real node: the same session, rules and delivery code on a
real Unix socket, an event loop in a thread of its own, the real client. The registry is
read from rows the test gives instead of Postgres.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from culture_chat.protocol.framing import MAX_LINE
from culture_chat.server.accounts import Accounts
from culture_chat.server.keys import NodeKey
from culture_chat.server.main import Server
from culture_chat.server.node import Node
from culture_chat.server.registry import Registry
from culture_chat.store import Store
from tests.server_support import short_dir


@dataclass
class InProcess:
    socket: Path
    secrets: dict[str, str]
    rows: list = field(default_factory=list)
    state: Path | None = None


@contextmanager
def in_process_node(
    rows: list,
    *,
    guests=None,
    agents: tuple[str, ...] = ("thor-alice", "thor-web"),
    webs: tuple[str, ...] = ("thor-web",),
    watch: bool = False,
) -> Iterator[InProcess]:
    """A node named thor whose registry copy is read from ``rows`` (the list may change).

    With ``watch`` the node watches its accounts file as ``server run`` does (every 0.5 s);
    without it, a change of the file reaches only the frames that read it."""
    with short_dir() as base:
        state, sock = base / "state", base / "node.sock"
        state.mkdir(mode=0o700)
        accounts = Accounts(state / "accounts.json")
        secrets = {name: accounts.add(name) for name in agents}
        for name in webs:
            accounts.set_web(name, True)
        handle = InProcess(sock, secrets, rows, state)
        loop = asyncio.new_event_loop()
        runner = threading.Thread(target=loop.run_forever, daemon=True)
        runner.start()
        store = Store(state / "node.db", "thor")
        parts: dict = {}

        async def start() -> None:
            node = Node("thor", store, NodeKey.load_or_create(state / "node.key"))
            node.start()
            registry = Registry(lambda: list(handle.rows), every=0.05)
            server = Server(node, accounts, registry, guests=guests)
            parts["refresher"] = asyncio.create_task(registry.run())
            if watch:
                parts["watcher"] = asyncio.create_task(server.watch_accounts())
            parts["server"] = server
            parts["listener"] = await asyncio.start_unix_server(
                server.handle, path=str(sock), limit=MAX_LINE
            )

        async def stop() -> None:
            parts["refresher"].cancel()
            if "watcher" in parts:
                parts["watcher"].cancel()
            parts["listener"].close()
            parts["server"].stop()
            await asyncio.sleep(0)  # let the closed sessions finish on the loop

        asyncio.run_coroutine_threadsafe(start(), loop).result(10)
        try:
            yield handle
        finally:
            asyncio.run_coroutine_threadsafe(stop(), loop).result(10)
            loop.call_soon_threadsafe(loop.stop)
            runner.join(10)
            store.close()
