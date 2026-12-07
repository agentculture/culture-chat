"""The embed program end to end: a real node, the test database as the embed role, a stand-in.

Acceptance (t14): while the stand-in gateway says hold, it counts 0 embedding requests. The count
is the stand-in's own, never the program's log. The program also sends one request at a time,
embeds only the rooms the account's mark names, writes each vector once, and puts no message
text in a log line.
"""

from __future__ import annotations

import os

import pytest

from culture_chat.embed.config import MODEL
from culture_chat.embed.main import Embedder, Settings
from culture_chat.server.accounts import Accounts
from tests.db_roles_support import EMBED_ROLE, login_as
from tests.embed_support import stand_in
from tests.server_support import connect, running_node

EMBED = "thor-embed"
TEXTS = ("the first plan, kept quiet", "a second thought", "and a third one")
OTHER = "Qwen/Qwen3-Embedding-0.6B"


class Run:
    def __init__(self, node, fake, dsn, alice, named, other, pg_conn):
        self.node, self.fake, self.dsn, self.alice = node, fake, dsn, alice
        self.named, self.other, self.pg_conn = named, other, pg_conn
        self.lines: list[str] = []

    def embedder(self, limit: int = 1000, state=None, model: str = MODEL) -> Embedder:
        host, port = self.fake.server.server_address[:2]
        settings = Settings(
            node_socket=self.node.socket,
            account=EMBED,
            credential=self.node.secrets[EMBED],
            dsn=self.dsn,
            key="k-" + os.urandom(8).hex(),
            gateway=(host, port),
            state=state,
            model=model,
        )
        return Embedder(settings, log=self.lines.append, limit=limit)

    def stored(self) -> list[tuple]:
        return self.pg_conn.execute(
            "SELECT message_id, room, model, vector_dims(embedding) FROM vectors ORDER BY 1"
        ).fetchall()


@pytest.fixture
def run(pg_admin_dsn: str, pg_dsn: str, pg_conn):
    with (
        running_node(agents=("thor-alice", EMBED)) as node,
        stand_in() as fake,
        login_as(pg_admin_dsn, pg_dsn, EMBED_ROLE) as dsn,
        connect(node, "thor-alice") as alice,
    ):
        named, other = alice.create_room("named"), alice.create_room("other")
        alice.join(named)
        alice.join(other)
        Accounts(node.state / "accounts.json").set_embed(EMBED, [named])
        yield Run(node, fake, dsn, alice, named, other, pg_conn)


def _post_all(run: Run) -> list[str]:
    ids = [run.alice.post(run.named, text) for text in TEXTS]
    run.alice.post(run.other, "a room nobody named")
    return ids


def test_while_the_gateway_says_hold_no_request_is_sent(run: Run) -> None:
    _post_all(run)
    run.fake.admit = False
    embedder = run.embedder()
    with embedder:
        embedder.step()
        embedder.step()
    assert run.fake.counts.embeddings == 0
    assert run.fake.counts.status >= 1  # it asked, and was told hold
    assert run.stored() == []
    assert sum("hold" in line for line in run.lines) == 1  # said once, not every pass


@pytest.mark.parametrize("body", [b"{}", b"not json", b'{"admit": "yes"}'])
def test_a_status_that_cannot_be_read_sends_nothing(run: Run, body: bytes) -> None:
    _post_all(run)
    run.fake.status_body = body
    with run.embedder() as embedder:
        embedder.step()
    assert run.fake.counts.embeddings == 0
    assert run.stored() == []


def test_on_admit_each_named_message_is_embedded_once_one_at_a_time(run: Run) -> None:
    ids = _post_all(run)
    run.fake.admit = False
    with run.embedder() as embedder:
        embedder.step()
        run.fake.admit = True
        run.fake.delay = 0.05
        embedder.step()
    assert run.fake.counts.embeddings == len(TEXTS)
    assert run.fake.counts.most_in_flight == 1
    assert run.stored() == sorted((i, run.named, MODEL, 256) for i in ids)
    assert [b["input"] for b in run.fake.counts.bodies] == list(TEXTS)
    assert any("hold ended" in line for line in run.lines)
    with run.embedder() as again:  # a restart: nothing is embedded twice
        again.step()
    assert run.fake.counts.embeddings == len(TEXTS)


def test_no_message_text_reaches_a_log_line(run: Run) -> None:
    _post_all(run)
    run.fake.embed_status = 400
    with run.embedder() as embedder:
        embedder.step()
    run.fake.embed_status = 503
    run.alice.post(run.named, "one more secret")
    with run.embedder() as embedder:
        embedder.step()
    joined = "\n".join(run.lines)
    assert "not embedded" in joined
    assert "secret" not in joined
    assert all(text not in joined for text in TEXTS)


def test_a_refused_message_is_skipped_and_a_failure_is_tried_again(run: Run) -> None:
    ids = _post_all(run)
    with run.embedder() as embedder:
        run.fake.embed_status = 503
        embedder.step()
        assert run.stored() == []
        run.fake.embed_status = 200
        embedder.step()
    assert [row[0] for row in run.stored()] == sorted(ids)


def test_a_small_queue_reads_the_rest_on_the_next_pass(run: Run) -> None:
    ids = _post_all(run)
    with run.embedder(limit=2) as embedder:
        embedder.step()
        assert len(run.stored()) == 2
        embedder.step()
    assert [row[0] for row in run.stored()] == sorted(ids)
    assert run.fake.counts.embeddings == len(TEXTS)


def test_the_vectors_are_written_under_the_configured_model(run: Run) -> None:
    ids = _post_all(run)
    with run.embedder(model=OTHER) as embedder:
        embedder.step()
    assert run.stored() == sorted((i, run.named, OTHER, 256) for i in ids)
    assert {b["model"] for b in run.fake.counts.bodies} == {OTHER}


def test_a_change_of_model_embeds_only_the_new_messages(run: Run) -> None:
    """One vector per message id: a message embedded under the old name keeps that vector."""
    old = _post_all(run)
    with run.embedder() as embedder:
        embedder.step()
    new = run.alice.post(run.named, "written after the change")
    with run.embedder(model=OTHER) as embedder:  # a restart with another model
        embedder.step()
    assert run.fake.counts.embeddings == len(TEXTS) + 1
    assert run.stored() == sorted(
        [(i, run.named, MODEL, 256) for i in old] + [(new, run.named, OTHER, 256)]
    )
