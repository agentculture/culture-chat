"""The compact program in tests: a real node, a compactor-marked account, a stand-in gateway.

No test reaches a real gateway or a model: the stand-in (``tests/embed_support.py``) answers the
chat route and counts every request itself, so a count is read from it, never from the
program's log.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from culture_chat.compact.config import Budgets
from culture_chat.compact.load import Budget
from culture_chat.compact.main import Compactor, Settings
from tests.embed_support import StandIn, stand_in
from tests.server_support import Node, compact_rooms, connect, running_node

COMPACT = "thor-compact"
MODEL = "stand-in-chat"


def log_rows(node: Node) -> int:
    conn = sqlite3.connect(f"file:{node.state / 'node.db'}?mode=ro", uri=True, timeout=5.0)
    try:
        return conn.execute("SELECT count(*) FROM log").fetchone()[0]
    finally:
        conn.close()


@dataclass
class Run:
    node: Node
    fake: StandIn
    alice: object
    room: str
    other: str
    lines: list[str] = field(default_factory=list)

    @property
    def asks_dir(self) -> Path:
        return self.node.state / "compact-asks"

    def compactor(self, budget: Budget | None = None, keep: int = 2, **kw) -> Compactor:
        host, port = self.fake.server.server_address[:2]
        settings = Settings(
            node_socket=self.node.socket,
            account=COMPACT,
            credential=self.node.secrets[COMPACT],
            key="k-" + os.urandom(8).hex(),
            asks_dir=self.asks_dir,
            gateway=(host, port),
            model=MODEL,
            interval_s=1.0,
            keep=keep,
            budgets=Budgets(budget or Budget(5, 100_000)),
            **kw,
        )
        return Compactor(settings, log=self.lines.append)

    def compactions(self, room: str | None = None) -> list[dict]:
        events = self.alice.history(room or self.room)
        return [e for e in events if e["type"] == "room.compaction"]


@contextmanager
def compact_run(agents: tuple[str, ...] = ()):
    """A node, alice's rooms ``named`` (named for the compactor) and ``other``, and a stand-in."""
    with (
        running_node(agents=("thor-alice", COMPACT, *agents), compactors=(COMPACT,)) as node,
        stand_in() as fake,
        connect(node, "thor-alice") as alice,
    ):
        room, other = alice.create_room("named"), alice.create_room("other")
        alice.join(room)
        alice.join(other)
        compact_rooms(node, COMPACT, [room])
        yield Run(node, fake, alice, room, other)


def post_many(run: Run, count: int, room: str | None = None) -> list[str]:
    return [run.alice.post(room or run.room, f"message number {i}") for i in range(count)]
