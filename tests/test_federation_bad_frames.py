"""Frames and connections a node must survive: an event frame outside the contract (on the
accepting and the dialling side), a relaying neighbour outside a room's scope, and more
connections than the cap on handshakes in progress.
"""

from __future__ import annotations

import socket
import time

from culture_chat.federation.certs import trust_entry
from culture_chat.federation.mesh import MAX_PENDING
from tests.federation_rogue import Rogue, RogueLink, RogueServer
from tests.federation_support import eventually, mesh, mesh_room, write_json
from tests.server_support import short_dir

TOO_FAR = 2**64 - 1  # over the contract's maximum position, 2**53 - 1


def _presence(rogue: Rogue) -> dict:
    me = {"kind": "agent", "id": f"{rogue.name}-x"}
    return rogue.event("presence.update", me, {"participant": me, "state": "online"})


def _entry(node) -> list[dict]:
    return [trust_entry(node.state / "node.key", node.name)]


def test_an_event_frame_with_a_position_over_the_maximum_is_a_protocol_error() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a",), [], extra_trust=[rogue.entry()]) as m:
            link = RogueLink(rogue, m["a"].port, _entry(m["a"]))
            try:
                link.send({"frame": "event", "position": TOO_FAR, "event": _presence(rogue)})
                bye = link.until_bye()
            finally:
                link.close()
            assert bye is not None
            assert bye["reason"] == "protocol_error"
            again = RogueLink(rogue, m["a"].port, _entry(m["a"]))  # the node still serves
            try:
                assert again.offer(_presence(rogue))["frame"] == "ack"
            finally:
                again.close()


def test_a_dialling_node_survives_a_bad_event_frame_and_dials_again() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a",), [], extra_trust=[rogue.entry()], start=False) as m:
            server = RogueServer(rogue, _entry(m["a"]))
            try:
                write_json(
                    m["a"].state / "peers.json",
                    [{"node": "m", "address": f"127.0.0.1:{server.port}"}],
                )
                m["a"].start()
                first = server.accept()
                first.send({"frame": "event", "position": TOO_FAR, "event": _presence(rogue)})
                bye = first.until_bye()
                first.close()
                second = server.accept()  # the dial loop is alive and dials again
                try:
                    answer = second.offer(_presence(rogue))
                finally:
                    second.close()
            finally:
                server.close()
            assert bye is not None
            assert bye["reason"] == "protocol_error"
            assert answer["frame"] == "ack"


def test_an_event_relayed_by_a_neighbour_outside_the_rooms_scope_is_refused() -> None:
    with short_dir() as folder:
        rogue = Rogue("m", folder)
        with mesh(("a", "b"), [], extra_trust=[rogue.entry()]) as m:
            room = mesh_room(m["a"], "ab", ["a", "b"])  # a and b are not linked
            create = m["a"].event(room)
            link = RogueLink(rogue, m["b"].port, _entry(m["b"]))
            try:
                refused = link.offer(create)
            finally:
                link.close()
            assert refused["frame"] == "refuse"
            assert refused["code"] == "out_of_scope"
            assert not m["b"].holds(room)
            assert [(r["id"], r["code"], r["peer"]) for r in m["b"].refusals()] == [
                (room, "out_of_scope", "m")
            ]


def _closed_at_once(port: int) -> bool:
    """Whether a new connection is closed by the node well before the TLS handshake timeout."""
    with socket.create_connection(("127.0.0.1", port), timeout=3) as extra:
        extra.settimeout(3)
        try:
            return extra.recv(1) == b""
        except ConnectionResetError:
            return True
        except TimeoutError:
            return False


def test_connections_beyond_the_cap_on_pending_handshakes_are_closed_at_once() -> None:
    with mesh(("a", "b"), []) as m:
        idle = [socket.create_connection(("127.0.0.1", m["a"].port)) for _ in range(MAX_PENDING)]
        try:
            time.sleep(0.5)  # the node has accepted them all; none has sent a byte
            assert _closed_at_once(m["a"].port)
        finally:
            for s in idle:
                s.close()
        write_json(m["b"].state / "peers.json", [{"node": "a", "address": m["a"].address}])
        eventually(lambda: m["b"].linked("a"), what="a link once the idle ones are gone")
