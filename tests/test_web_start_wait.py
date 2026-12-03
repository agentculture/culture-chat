"""The web program waits a bounded time for a database that is not ready, and no longer.

Seen on a real machine (2026-12-03): started beside the node at an install, the web program
was refused by the database (the node's migration had not yet granted its role the right to
connect), exited, and ``service start`` reported a failure on a start that then worked.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from culture_chat.db import DatabaseError, NotReady, SchemaBehind, SchemaError
from culture_chat.web import main
from culture_chat.web.config import WebConfig
from culture_chat.web.sessions import Sessions


def _settings(wait: float) -> main.Settings:
    return main.Settings(
        listen=Path("/x/web.sock"),
        config=WebConfig(),
        node_socket=Path("/x/node.sock"),
        dsn="postgresql://stand-in",
        database_wait=wait,
    )


def _failing(monkeypatch, errors: list[Exception]) -> list[int]:
    calls: list[int] = []

    def fake_open(_dsn: str) -> str:
        calls.append(1)
        if errors:
            raise errors.pop(0)
        return "sessions"

    monkeypatch.setattr(Sessions, "open", staticmethod(fake_open))
    monkeypatch.setattr(main, "DATABASE_RETRY", 0.01)
    return calls


def test_a_database_that_is_not_ready_is_tried_again(monkeypatch) -> None:
    calls = _failing(monkeypatch, [NotReady("no answer"), SchemaBehind("older")])
    assert main._open_sessions(_settings(5.0)) == "sessions"
    assert len(calls) == 3


def test_the_wait_is_bounded_and_zero_fails_at_once(monkeypatch) -> None:
    calls = _failing(monkeypatch, [NotReady("no answer")] * 50)
    settings = _settings(0.0)
    with pytest.raises(main.StartError, match="no answer"):
        main._open_sessions(settings)
    assert len(calls) == 1


@pytest.mark.parametrize("error", [DatabaseError("a role with more rights"), SchemaError("newer")])
def test_a_refusal_that_will_not_pass_is_not_tried_again(monkeypatch, error) -> None:
    calls = _failing(monkeypatch, [error])
    settings = _settings(5.0)
    with pytest.raises(main.StartError):
        main._open_sessions(settings)
    assert len(calls) == 1


def test_the_schema_cases_are_told_apart() -> None:
    assert issubclass(SchemaBehind, NotReady)
    assert issubclass(SchemaBehind, SchemaError)
    assert not issubclass(SchemaError, NotReady)
