"""The pieces of the link layer: trust list, addresses, certificates, peer authentication."""

from __future__ import annotations

import json
import ssl

import pytest

from culture_chat.federation import tlsctx
from culture_chat.federation.certs import cert_der, public_key_b64, trust_entry
from culture_chat.federation.trust import TrustError, TrustList, parse_address, read_peers
from culture_chat.server.keys import NodeKey
from tests.federation_rogue import Rogue, RogueLink
from tests.federation_support import mesh
from tests.server_support import short_dir


def test_the_certificate_is_the_same_at_every_start_and_carries_the_node_key() -> None:
    with short_dir() as d:
        key = NodeKey.load_or_create(d / "node.key")
        first, second = cert_der(d / "node.key", "thor"), cert_der(d / "node.key", "thor")
        assert first == second
        assert public_key_b64(first) == key.public_b64
        assert trust_entry(d / "node.key", "thor")["node"] == "thor"


def test_a_trust_list_refuses_one_name_for_two_keys_or_one_key_for_two_names() -> None:
    with short_dir() as d:
        NodeKey.load_or_create(d / "x.key")
        NodeKey.load_or_create(d / "y.key")
        x, y = trust_entry(d / "x.key", "thor"), trust_entry(d / "y.key", "thor")
        with pytest.raises(TrustError):
            TrustList.from_entries([x, y])
        renamed = dict(x, node="odin")
        with pytest.raises(TrustError):
            TrustList.from_entries([x, renamed])
        with pytest.raises(TrustError):
            TrustList.from_entries([{"node": "Thor", "cert": x["cert"]}])
        trust = TrustList.from_entries([x])
        assert trust.node_of(cert_der(d / "x.key", "thor")) == "thor"
        assert trust.node_of(cert_der(d / "y.key", "thor")) is None
        assert trust.key_of("thor") == public_key_b64(cert_der(d / "x.key", "thor"))
        assert TrustList.load(d / "missing.json").names() == []


def test_addresses_are_ip_and_port_and_never_a_host_name() -> None:
    assert parse_address("127.0.0.1:7100") == ("127.0.0.1", 7100)
    assert parse_address("[::1]:7100") == ("::1", 7100)
    for bad in ("thor:7100", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:70000", "[::1]7100", ""):
        with pytest.raises(ValueError):
            parse_address(bad)


def test_a_peers_file_names_nodes_and_addresses() -> None:
    with short_dir() as d:
        (d / "peers.json").write_text(json.dumps([{"node": "thor", "address": "127.0.0.1:9"}]))
        assert read_peers(d / "peers.json") == [("thor", ("127.0.0.1", 9))]
        (d / "bad.json").write_text(json.dumps([{"node": "thor", "address": "thor:9"}]))
        with pytest.raises(TrustError):
            read_peers(d / "bad.json")
        assert read_peers(d / "none.json") == []


def _link_and_read(rogue, port, trusted) -> None:
    link = RogueLink(rogue, port, trusted)
    link.read(timeout=5)


def test_a_peer_outside_the_trust_list_is_disconnected_before_any_frame() -> None:
    with short_dir() as folder:
        stranger = Rogue("m", folder)
        with mesh(("a",), []) as m:
            trusted = [trust_entry(m["a"].state / "node.key", "a")]
            with pytest.raises((ssl.SSLError, ConnectionError, OSError)):
                _link_and_read(stranger, m["a"].port, trusted)


def test_a_client_refuses_a_server_whose_key_it_does_not_trust() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a",), [], extra_trust=[rogue.entry()]) as m:
            with short_dir() as other:
                NodeKey.load_or_create(other / "node.key")
                wrong = [trust_entry(other / "node.key", "a")]  # not a's real key
                with pytest.raises((ssl.SSLError, ConnectionError)):
                    RogueLink(rogue, m["a"].port, wrong)
                RogueLink(rogue, m["a"].port, [trust_entry(m["a"].state / "node.key", "a")]).close()


def test_a_hello_with_another_name_than_the_trust_list_gives_the_key_is_closed() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a",), [], extra_trust=[rogue.entry()]) as m:
            rogue.name = "b"  # hello says b; a's trust list names the key m
            link = RogueLink(rogue, m["a"].port, [trust_entry(m["a"].state / "node.key", "a")])
            try:
                frames = []
                while True:
                    frame = link.read(timeout=5)
                    frames.append(frame)
                    if frame.get("frame") == "bye":
                        break
            except ConnectionError:
                pass
            finally:
                link.close()
            assert {"frame": "bye", "reason": "policy"}.items() <= frames[-1].items()


def _contexts(d) -> list[ssl.SSLContext]:
    NodeKey.load_or_create(d / "node.key")
    cert = tlsctx.write_cert(d / "node.key", "thor", d / "link.crt")
    return [
        tlsctx.context(server=server, cert=cert, key=d / "node.key", trust=TrustList([]))
        for server in (True, False)
    ]


@pytest.mark.parametrize("side", [0, 1], ids=["server", "client"])
def test_the_tls_context_allows_tls_1_3_only_and_no_tickets(side: int) -> None:
    with short_dir() as d:
        ctx = _contexts(d)[side]
        assert ctx.minimum_version == ssl.TLSVersion.TLSv1_3
        assert ctx.maximum_version == ssl.TLSVersion.TLSv1_3
        assert ctx.options & ssl.OP_NO_TICKET
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert not ctx.check_hostname


def test_a_second_different_event_under_one_id_is_a_counted_conflict() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a",), [], extra_trust=[rogue.entry()]) as m:
            me = {"kind": "agent", "id": "m-x"}
            first = rogue.event("presence.update", me, {"participant": me, "state": "online"})
            rogue.seq -= 1  # sign another event under the same id
            second = rogue.event("presence.update", me, {"participant": me, "state": "away"})
            assert first["id"] == second["id"]
            link = RogueLink(rogue, m["a"].port, [trust_entry(m["a"].state / "node.key", "a")])
            try:
                assert link.offer(first)["frame"] == "ack"
                assert link.offer(dict(first))["frame"] == "ack"  # a duplicate: no refusal
                refused = link.offer(second)
            finally:
                link.close()
            assert refused["code"] == "conflict"
            assert m["a"].event(first["id"]) == first  # the first is kept
            assert [(r["id"], r["code"]) for r in m["a"].refusals()] == [(first["id"], "conflict")]
            assert len(m["a"].rows("SELECT 1 FROM audit")) == 1


def test_a_node_with_an_invalid_trust_list_or_listen_address_does_not_start() -> None:
    import subprocess
    import sys

    with short_dir() as d:
        (d / "state").mkdir(mode=0o700)
        (d / "state" / "trust.json").write_text('[{"node": "x", "cert": "not base64"}]')
        base = [sys.executable, "-m", "culture_chat", "server", "run", "--node", "a"]
        base += ["--socket", str(d / "n.sock"), "--state-dir", str(d / "state")]
        bad_trust = subprocess.run(base + ["--listen", "127.0.0.1:9"], capture_output=True)
        assert bad_trust.returncode == 2
        assert b"trust" in bad_trust.stderr
        (d / "state" / "trust.json").write_text("[]")
        by_name = subprocess.run(base + ["--listen", "thor:7100"], capture_output=True)
        assert by_name.returncode == 2
        assert b"hint:" in by_name.stderr
