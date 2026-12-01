"""The files a node watches and writes, and the bound on a link's write buffer.

``peers.json`` is read again while the node runs (``links dial`` and ``links forget``
take effect without a restart); the trust list is read again when its time or size
changes; the CLI's atomic writes use a temporary name of their own process.
"""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

from culture_chat.federation.certs import trust_entry
from culture_chat.federation.link import MAX_WRITE_BUFFER, Link
from culture_chat.federation.mesh import TRUST_CHECK_EVERY
from culture_chat.federation.trust import write_list
from culture_chat.federation.watch import TrustWatch
from culture_chat.server.keys import NodeKey
from tests.federation_support import eventually, mesh, write_json
from tests.server_support import short_dir


def test_a_peer_added_to_the_peers_file_is_dialled_without_a_restart() -> None:
    with mesh(("a", "b"), []) as m:
        write_json(m["a"].state / "peers.json", [{"node": "b", "address": m["b"].address}])
        m.wait_linked([("a", "b")])


def test_a_forgotten_peer_is_no_longer_dialled_and_its_link_closes() -> None:
    with mesh(("a", "b"), [("a", "b")]) as m:
        write_json(m["a"].state / "peers.json", [])
        cut = TRUST_CHECK_EVERY + 2.0
        eventually(lambda: "a" not in m["b"].status().get("links", {}), timeout=cut, what="cut")
        time.sleep(cut)  # the backoff after a link is 1 second: a redial would show by now
        assert "b" not in m["a"].status().get("links", {})


def test_the_trust_list_is_read_again_when_its_size_changes_under_the_same_time() -> None:
    with short_dir() as d:
        for name in ("x", "y"):
            NodeKey.load_or_create(d / f"{name}.key")
        path = d / "trust.json"
        write_json(path, [trust_entry(d / "x.key", "thor")])
        watch = TrustWatch(path)
        watch.refresh()
        held = os.stat(path).st_mtime_ns
        write_json(path, [trust_entry(d / "x.key", "thor"), trust_entry(d / "y.key", "odin")])
        os.utime(path, ns=(held, held))
        assert watch.refresh() is not None
        assert watch.trust.names() == ["odin", "thor"]


def test_an_atomic_write_does_not_use_a_temporary_name_another_process_may_hold() -> None:
    with short_dir() as d:
        (d / "peers.json.tmp").mkdir()  # what a fixed temporary name would collide with
        write_list(d / "peers.json", [{"node": "thor", "address": "127.0.0.1:7100"}])
        assert (d / "peers.json").read_text().count("thor") == 1
        assert [p.name for p in d.iterdir() if p.name != "peers.json.tmp"] == ["peers.json"]


class _Transport:
    def __init__(self, size: int):
        self.size, self.aborted = size, False

    def get_write_buffer_size(self) -> int:
        return self.size

    def abort(self) -> None:
        self.aborted = True


class _Writer:
    def __init__(self, size: int):
        self.transport, self.data = _Transport(size), b""

    def is_closing(self) -> bool:
        return self.transport.aborted

    def write(self, data: bytes) -> None:
        self.data += data

    def close(self) -> None:
        self.transport.aborted = True


def _link(buffered: int) -> tuple[Link, _Writer]:
    writer = _Writer(buffered)
    mesh = SimpleNamespace(node=SimpleNamespace(store=None))
    return Link(mesh, "thor", None, writer, "thor", "e", b""), writer


def test_a_link_whose_write_buffer_passes_the_limit_is_closed() -> None:
    link, writer = _link(MAX_WRITE_BUFFER + 1)
    link.write({"frame": "ack", "position": 1})
    assert link.closed
    assert writer.transport.aborted


def test_a_link_under_the_write_buffer_limit_stays_open() -> None:
    link, writer = _link(MAX_WRITE_BUFFER)
    link.write({"frame": "ack", "position": 1})
    assert not link.closed
    assert writer.data.endswith(b"\n")
