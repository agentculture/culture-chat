"""The web program's side of compaction: each room's budget, and the operator's ask.

Design record Decision 11: the operator may ask for a compaction from the page ("Compact now");
a person who is not the operator may not, and the page does not show them the control. Who the
operator is on the page is the web program's configuration (``operators`` in ``web.json``; none
by default). An ask is a file the compact program takes up (``culture_chat/compact/asks.py``),
written in the node's state directory, which the web program shares with the compact program on
the same node and the same OS user. The budgets are read from the compact program's own
configuration (``compact.json``), so the page shows the budget the program compacts against.

The file work is small, and runs off the event loop all the same.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from culture_chat.compact import asks
from culture_chat.compact.config import budgets
from culture_chat.compact.load import Budget


class Compaction:
    def __init__(self, state: Path):
        self.asks_dir = asks.directory(state)
        self.config = state / "compact.json"

    async def budget(self, room: str) -> Budget:
        found = await asyncio.to_thread(budgets, self.config)
        return found.of(room)

    async def waiting(self, room: str) -> bool:
        return await asyncio.to_thread(asks.waiting, self.asks_dir, room)

    async def ask(self, room: str, email: str) -> bool:
        """Write the ask; raises ``asks.AskError`` or ``OSError`` when it cannot."""
        return await asyncio.to_thread(asks.ask, self.asks_dir, room, f"page {email}")
