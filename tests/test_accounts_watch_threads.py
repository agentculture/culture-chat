"""The accounts watcher reads the file in the executor and changes shared state on the loop.

``Server.enforce_accounts`` used to run ``why_stop`` in an executor thread, which wrote the
node's ``_unusable`` and the shared ``Accounts`` cache while the loop wrote them too. Now the
thread only reads the file (``Accounts.load`` writes nothing), and the cache, ``_unusable``
and every decision change on the loop.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from culture_chat.server.accounts import Accounts
from culture_chat.server.main import Server

ALICE, FILE = "thor-alice", "accounts.json"


class _Session:
    """A signed-in agent session, as much of one as the watcher reads."""

    def __init__(self, server: Server, closed: list) -> None:
        self.server = server
        self.participant = {"kind": "agent", "id": ALICE}
        self.agent, self.person, self.owner = ALICE, None, None
        self.writer = SimpleNamespace(close=lambda: None)
        self.closed = closed

    def error(self, *args) -> None:
        self.closed.append(args)

    def end(self, why: str) -> None:
        """Ended by the watcher; nothing more to do here."""


def test_load_reads_the_file_and_changes_nothing(tmp_path) -> None:
    accounts = Accounts(tmp_path / FILE)
    accounts.add(ALICE)
    assert accounts._cache is None
    loaded = accounts.load()
    assert accounts._cache is None  # nothing shared is written by the read
    accounts.adopt(loaded)
    assert accounts._cache == loaded
    assert accounts.state(ALICE) == "active"  # the adopted copy answers
    (tmp_path / FILE).write_text("{ not json")
    broken = Accounts(tmp_path / FILE).load()
    assert broken is not None
    assert isinstance(broken[1], ValueError)


def test_every_decision_and_state_change_runs_on_the_loop(tmp_path, monkeypatch) -> None:
    accounts = Accounts(tmp_path / FILE)
    accounts.add(ALICE)
    accounts.set_state(ALICE, "suspended")
    node = SimpleNamespace(listeners=[])
    server = Server(node, accounts)  # type: ignore[arg-type]
    threads: dict[str, set[int]] = {}
    for name in ("why_stop", "accounts_unusable"):
        real = getattr(server, name)

        def spy(*args, _real=real, _name=name):
            threads.setdefault(_name, set()).add(threading.get_ident())
            return _real(*args)

        monkeypatch.setattr(server, name, spy)
    real_adopt = accounts.adopt
    monkeypatch.setattr(
        accounts,
        "adopt",
        lambda loaded: threads.setdefault("adopt", set()).add(threading.get_ident())
        or real_adopt(loaded),
    )
    closed: list = []
    server.sessions.add(_Session(server, closed))  # type: ignore[arg-type]
    loop_thread: list[int] = []

    async def scenario() -> None:
        loop_thread.append(threading.get_ident())
        await server.enforce_accounts()
        (tmp_path / FILE).write_text("{ not json")
        await server.enforce_accounts()

    asyncio.run(scenario())
    assert closed == [("suspended", "the account is no longer active")]
    assert threads["why_stop"] == set(loop_thread)
    assert threads["adopt"] == set(loop_thread)
    assert threads["accounts_unusable"] == set(loop_thread)
