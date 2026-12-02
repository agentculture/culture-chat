"""Sign-in is limited per login, and one person holds a bounded number of sessions.

Every sign-in attempt costs the node one ``hello.person`` and, when it succeeds, one row in
``web_sessions``. One login may try 10 times a minute (counted in memory); past it the attempt
is refused 429 before the node is asked. A person holds at most 20 live sessions: a new one past
it ends the oldest.
"""

from __future__ import annotations

import asyncio

from culture_chat.web.limits import SignInLimit
from culture_chat.web.sessions import MAX_PER_PERSON, Sessions, hash_id
from tests.db_roles_support import WEB_ROLE, login_as
from tests.person_support import ANN, add_person
from tests.web_support import call, web_on_node


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_login_may_try_a_few_times_a_minute_and_again_after() -> None:
    clock = Clock()
    limit = SignInLimit(most=3, window=60.0, clock=clock)
    assert [limit.wait("a@x") for _ in range(3)] == [0, 0, 0]
    assert limit.wait("a@x") == 60
    assert limit.wait("b@x") == 0  # another login is counted apart
    clock.now += 59.5
    assert limit.wait("a@x") == 1
    clock.now += 0.5
    assert limit.wait("a@x") == 0


def test_the_counts_forget_quiet_logins_when_many_are_kept(monkeypatch) -> None:
    import culture_chat.web.limits as limits

    monkeypatch.setattr(limits, "MAX_LOGINS", 5)
    clock = Clock()
    limit = SignInLimit(most=3, window=60.0, clock=clock)
    for i in range(5):
        limit.wait(f"{i}@x")
    clock.now += 61
    limit.wait("new@x")
    assert len(limit) == 1


def test_an_unapproved_login_that_keeps_trying_is_refused_before_the_node(pg_dsn) -> None:
    stranger = "stranger@example.com"
    with web_on_node(pg_dsn, tap=True) as (_node, web, tap):
        statuses = [call(web, "POST", "/api/session", stranger).status for _ in range(10)]
        assert statuses == [403] * 10
        hellos = len([f for f in tap.frames() if f.get("frame") == "hello"])
        refused = call(web, "POST", "/api/session", stranger)
        assert refused.status == 429
        assert refused.json()["error"] == "too_many_sign_ins"
        assert int(refused.header("Retry-After")) >= 1
        assert len([f for f in tap.frames() if f.get("frame") == "hello"]) == hellos


def test_a_person_holds_at_most_twenty_sessions_and_the_oldest_ends(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)

    async def main(web_dsn: str) -> None:
        sessions = Sessions.open(web_dsn)
        try:
            made = []
            for _ in range(MAX_PER_PERSON):
                session_id, ended = await sessions.create(ANN)
                assert ended == []
                made.append(session_id)
            newest, ended = await sessions.create(ANN)
            assert ended == [hash_id(made[0])]
            assert await sessions.lookup(made[0]) is None
            assert await sessions.lookup(made[1]) is not None
            assert await sessions.lookup(newest) is not None
        finally:
            sessions.close()

    with login_as(pg_dsn, pg_dsn, WEB_ROLE) as web_dsn:
        asyncio.run(main(web_dsn))
    count = pg_conn.execute("SELECT count(*) FROM web_sessions WHERE email = %s", (ANN,))
    assert count.fetchone()[0] == MAX_PER_PERSON
