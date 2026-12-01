"""The bridge's link to the core: malformed framing, over-size answers, version re-checks, backoff."""

from __future__ import annotations

import pytest

from culture_chat.bridge import unixhttp
from culture_chat.bridge.backoff import Backoff
from culture_chat.bridge.core import CoreClient, CoreError
from tests.bridge_fake_core import FakeCore
from tests.bridge_support import rig, steps
from tests.server_support import short_dir

RUN = "thor-worker.run.01JDQ5V7M2K8X9Y0Z1A2B3C4D5"
OK = b"HTTP/1.1 200 OK\r\n"


@pytest.mark.parametrize(
    "answer",
    [
        OK + b"Content-Length: abc\r\n\r\n{}",
        OK + b"Content-Length: -1\r\n\r\n{}",
        OK + b"Content-Length: +2\r\n\r\n{}",
        OK + b"Content-Length: \xb2\r\n\r\n{}",
        OK + b"Transfer-Encoding: chunked\r\n\r\nzz\r\n{}\r\n0\r\n\r\n",
        OK + b"Transfer-Encoding: chunked\r\n\r\n-2\r\n{}\r\n0\r\n\r\n",
        OK + b"Transfer-Encoding: chunked\r\n\r\n\r\n{}\r\n0\r\n\r\n",
        OK + b"Transfer-Encoding: chunked\r\n\r\n2\r\n{}XX0\r\n\r\n",
        b"HTTP/1.1 2\xb20 OK\r\nContent-Length: 2\r\n\r\n{}",
    ],
)
def test_malformed_framing_is_an_http_error_never_a_value_error(answer: bytes) -> None:
    with pytest.raises(unixhttp.HttpError):
        unixhttp._parse(answer)


def test_an_over_size_answer_is_its_own_error(monkeypatch) -> None:
    monkeypatch.setattr(unixhttp, "MAX_RESPONSE", 512)
    monkeypatch.setattr(unixhttp, "_MAX_HEAD", 512)
    with short_dir() as base:
        core = FakeCore(base / "core.sock").start()
        try:
            run_id = _new_run(core)
            core.say(run_id, "x" * 2000)
            client = CoreClient(core.path)
            with pytest.raises(CoreError) as err:
                client.events(run_id)
            assert err.value.code == "too_large"  # not "unavailable"
        finally:
            core.stop()


def _new_run(core: FakeCore) -> str:
    body = {"agent_id": "thor-worker", "harness": "stub", "repo": "/srv/repo", "task": "t"}
    body["caller"] = {"kind": "agent", "id": "thor-alice"}
    return CoreClient(core.path).submit(body)["run"]["id"]


def _small_cap(monkeypatch, size: int = 4096) -> None:
    monkeypatch.setattr(unixhttp, "MAX_RESPONSE", size)
    monkeypatch.setattr(unixhttp, "_MAX_HEAD", 1024)


def test_a_large_events_page_is_read_in_smaller_pages_and_the_result_is_posted(monkeypatch):
    with rig() as r:
        logged: list[str] = []
        bridge = r.bridge()
        bridge.log = logged.append
        run_id = r.submit()
        for n in range(12):
            r.core.say(run_id, f"{n}:" + "y" * 900)
        r.core.state(run_id, "succeeded")
        _small_cap(monkeypatch)
        steps(bridge)
        assert len(r.run_posts(run_id, "result")) == 1
        assert any("over the" in line and "cap" in line for line in logged)
        limits = [q[1] for q in r.core.requests if q[1].endswith("/events")]
        assert limits  # read in pages


def test_one_event_over_the_cap_stalls_the_run_and_says_why_once(monkeypatch):
    with rig() as r:
        logged: list[str] = []
        bridge = r.bridge()
        bridge.log = logged.append
        run_id = r.submit()
        r.core.say(run_id, "z" * 8000)
        r.core.state(run_id, "succeeded")
        _small_cap(monkeypatch)
        steps(bridge, 4)
        record = r.store.record(run_id)
        assert record["skip"] == "stalled"
        assert "larger than" in record["skip_detail"]
        stalled = [x for x in r.store.audit_lines() if x["reason"] == "stalled"]
        assert len(stalled) == 1
        assert sum("stalled" in line for line in logged) == 1


def test_the_version_is_read_again_after_the_core_was_lost() -> None:
    with short_dir() as base:
        core = FakeCore(base / "core.sock").start()
        client = CoreClient(core.path)
        client.version()
        core.stop()
        with pytest.raises(CoreError) as err:
            client.run(RUN)
        assert err.value.code == "unavailable"
        newer = FakeCore(base / "core.sock", api="4.1").start()
        try:
            with pytest.raises(CoreError) as err:
                client.run(RUN)
            assert err.value.code == "incompatible_version"
            assert newer.requests == [("GET", "/v1/version", None)]
        finally:
            newer.stop()


def test_the_version_is_read_again_after_an_answer_failed_validation() -> None:
    with short_dir() as base:
        core = FakeCore(base / "core.sock").start()
        try:
            run_id = _new_run(core)
            client = CoreClient(core.path)
            client.run(run_id)
            core.corrupt.add("run")
            with pytest.raises(CoreError) as err:
                client.run(run_id)
            assert err.value.code == "internal"
            core.corrupt.clear()
            core.requests.clear()
            client.run(run_id)
            assert [q[1] for q in core.requests] == ["/v1/version", f"/v1/runs/{run_id}"]
        finally:
            core.stop()


def test_an_incompatible_core_stops_the_bridge_rather_than_failing_every_poll():
    with rig() as r:
        bridge = r.bridge()
        r.submit()
        r.core.stop()
        steps(bridge, 1)  # unavailable: the version will be read again
        newer = FakeCore(r.core.path, api="4.1").start()
        r.stack.callback(newer.stop)
        bridge.backoff = Backoff(first=0.0)
        with pytest.raises(CoreError) as err:
            steps(bridge, 1)
        assert err.value.code == "incompatible_version"


def test_a_repeated_error_is_logged_once_and_read_less_often():
    with rig() as r:
        now = [0.0]
        logged: list[str] = []
        bridge = r.bridge()
        bridge.log = logged.append
        bridge.backoff = Backoff(first=1.0, cap=8.0, clock=lambda: now[0])
        run_id = r.submit()
        r.core.corrupt.add("event_page")
        steps(bridge, 10)  # the clock does not move: one read, one line
        reads = [q for q in r.core.requests if q[1].endswith("/events")]
        assert len(reads) == 1
        now[0] = 1.5
        steps(bridge, 3)
        reads = [q for q in r.core.requests if q[1].endswith("/events")]
        assert len(reads) == 2
        assert sum(run_id in line for line in logged) == 1


def test_backoff_doubles_up_to_its_cap_and_resets_on_success():
    now = [0.0]
    b = Backoff(first=1.0, cap=4.0, clock=lambda: now[0])
    assert b.failed("k", "boom") is True
    assert b.ready("k") is False
    now[0] = 1.0
    assert b.ready("k") is True
    assert b.failed("k", "boom") is False  # the same error: not logged again
    now[0] = 2.9
    assert b.ready("k") is False  # waits 2 s now
    now[0] = 3.0
    b.failed("k", "boom")
    b.failed("k", "boom")
    assert b.delay("k") == 4.0
    assert b.failed("k", "other") is True  # a different error is logged
    b.ok("k")
    assert b.ready("k") is True
