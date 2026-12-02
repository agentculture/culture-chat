"""Acceptance: 50 person sessions stay open and a slow reader does not delay the others.

Real sockets end to end: a real node with Postgres, the real ``culture-chat web`` process, and
50 browsers played by plain Unix sockets, each with its own event stream. One of them stops
reading. The web program bounds what it holds for each stream (``stream_buffer``) and closes
the stream of a reader that falls behind; the node session of every person keeps reading, so
the others are not held back.

Non-delay is shown by order, not by sleeping: every fast reader receives the barrier message
while the slow reader has still read nothing past its stream's first event, and within a bound.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from tests.person_support import add_person, open_person, room_with
from tests.web_support import Stream, on, sign_in, web_on_node

PEOPLE = [f"p{i:02d}@example.com" for i in range(50)]
BULK = 80  # messages of 15 000 characters (1.2 MB): far more than a stream may hold unread
BUFFER = 256 * 1024  # what the web program may hold for one stream (stream_buffer)
BOUND = 10.0  # seconds from the barrier's post to the last fast reader that receives it


def until_bytes(stream: Stream, wanted: bytes) -> bool:
    """Read raw bytes until ``wanted`` arrives (cheap: no JSON); false when the stream ends."""
    tail = stream.buf
    stream.buf = b""
    while wanted not in tail:
        chunk = stream.sock.recv(262144)
        if not chunk:
            return False
        tail = tail[-len(wanted) :] + chunk
    return True


def _prepare(pg_conn, node) -> tuple:
    alice, room = room_with(node)
    for email in PEOPLE:
        add_person(pg_conn, email, rooms=(room,))

    def join(email: str) -> None:
        with open_person(node, email) as person:
            person.join(room)

    with ThreadPoolExecutor(10) as pool:
        list(pool.map(join, PEOPLE))
    return alice, room


def test_fifty_sessions_stay_open_and_a_slow_reader_delays_nobody(pg_conn, pg_dsn) -> None:
    config = on(stream_buffer=BUFFER)
    env = {"CULTURE_CHAT_REGISTRY_REFRESH": "0.05"}
    with web_on_node(pg_dsn, config, node_env=env) as (node, web, _):
        alice, room = _prepare(pg_conn, node)
        with ThreadPoolExecutor(10) as pool:
            cookies = dict(zip(PEOPLE, pool.map(lambda e: sign_in(web, e), PEOPLE)))
        slow_email, fast_emails = PEOPLE[0], PEOPLE[1:]
        slow = Stream(web, slow_email, cookies[slow_email], rcvbuf=4096)
        fast = [Stream(web, e, cookies[e]) for e in fast_emails]
        try:
            assert slow.head() == 200
            assert slow.next()[0] == "ready"
            for stream in fast:
                assert stream.head() == 200
                assert stream.next()[0] == "ready"
            # the slow reader reads nothing from here on
            got: dict[int, float] = {}
            lock = threading.Lock()

            def read(i: int, stream: Stream, text: str) -> None:
                if until_bytes(stream, f'"text":"{text}"'.encode()):
                    with lock:
                        got[i] = time.monotonic()

            def run_round(text: str) -> float:
                threads = [
                    threading.Thread(target=read, args=(i, s, text), daemon=True)
                    for i, s in enumerate(fast)
                ]
                for t in threads:
                    t.start()
                for n in range(BULK if text == "barrier one" else 0):
                    alice.post(room, f"{n:03d} " + "x" * 15000)
                posted = time.monotonic()
                alice.post(room, text)
                for t in threads:
                    t.join(timeout=60)
                assert len(got) == len(fast), f"{len(got)} of {len(fast)} received {text}"
                latest = max(got.values()) - posted
                got.clear()
                return latest

            assert run_round("barrier one") < BOUND
            # the slow reader's stream was closed: what it holds ends before the barrier
            slow.sock.settimeout(10)
            texts = []
            try:
                while True:
                    name, data = slow.next()
                    texts.append(data)
            except ConnectionError:
                pass
            assert not any("barrier one" in t for t in texts)
            assert len(texts) < BULK  # it was cut off part way, not merely slow to finish
            # the 49 others are still open and still receive
            assert run_round("barrier two") < BOUND
            # the slow person reconnects and receives again
            again = Stream(web, slow_email, cookies[slow_email])
            try:
                assert again.head() == 200
                assert again.next()[0] == "ready"
                alice.post(room, "barrier three")
                assert again.chat_until("barrier three")
            finally:
                again.close()
        finally:
            slow.close()
            for stream in fast:
                stream.close()
