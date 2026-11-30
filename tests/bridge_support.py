"""A real chat node, a fake core speaking control API 4.0, and a bridge between them."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from culture_chat.bridge.core import CoreClient
from culture_chat.bridge.service import Bridge
from culture_chat.bridge.store import BridgeStore
from culture_chat.bridge.submit import submit
from culture_chat.store import order_key
from tests.bridge_fake_core import FakeCore
from tests.server_support import Node, connect, running_node

BRIDGE, ALICE, BOB = "thor-bridge", "thor-alice", "thor-bob"
AGENT = "thor-worker"


@dataclass
class Rig:
    node: Node
    core: FakeCore
    store: BridgeStore
    alice: Any
    room: str
    stack: ExitStack
    base: Path

    def bridge(self, store: BridgeStore | None = None) -> Bridge:
        """A started bridge with its own chat session; closed with the rig."""
        chat = self.stack.enter_context(connect(self.node, BRIDGE))
        bridge = Bridge(chat, CoreClient(self.core.path, timeout=5), store or self.store)
        bridge.start()
        return bridge

    def submit(self, task: str = "say hello", *, room: Any = "default", **kw: Any) -> str:
        run = submit(
            CoreClient(self.core.path, timeout=5),
            self.store,
            owner=kw.pop("owner", ALICE),
            bridge_id=BRIDGE,
            agent_id=kw.pop("agent_id", AGENT),
            harness="stub",
            repo="/srv/repo",
            task=task,
            room=self.room if room == "default" else room,
            **kw,
        )
        return run["id"]

    def history(self, room: str | None = None) -> list[dict[str, Any]]:
        return self.alice.history(room or self.room)

    def run_posts(self, run_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        return [
            e
            for e in self.history()
            if e["type"] == "message.post"
            and e["data"].get("run", {}).get("run_id") == run_id
            and (kind is None or e["data"]["run"]["kind"] == kind)
        ]

    def node_events(self) -> list[dict[str, Any]]:
        """Every event in the node's log, read from its store file (read-only)."""
        return [json.loads(raw) for (raw,) in self._query("SELECT raw FROM log ORDER BY position")]

    def stored_presence(self) -> list[tuple]:
        return self._query("SELECT participant, state, status FROM presence")

    def _query(self, sql: str) -> list[tuple]:
        uri = f"file:{self.node.state / 'node.db'}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return list(conn.execute(sql))

    def thread(self, root: str) -> list[dict[str, Any]]:
        return sorted(
            [e for e in self.history() if e["data"].get("thread") == root or e["id"] == root],
            key=order_key,
        )


@contextmanager
def rig() -> Iterator[Rig]:
    with running_node(agents=(BRIDGE, ALICE, BOB), bridges=(BRIDGE,)) as node, ExitStack() as stack:
        base = node.socket.parent.parent
        core = FakeCore(base / "core.sock").start()
        stack.callback(core.stop)
        store = BridgeStore(base / "bridge", base / "tokens")
        alice = stack.enter_context(connect(node, ALICE))
        room = alice.create_room("work")
        alice.join(room)
        yield Rig(node, core, store, alice, room, stack, base)


def steps(bridge: Bridge, count: int = 3) -> None:
    for _ in range(count):
        bridge.step(wait=0.2)
