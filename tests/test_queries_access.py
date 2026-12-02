"""Each query frame returns nothing of a room the asker may not see (t7, c23, c44).

The same access functions delivery uses decide it: a person and a personal agent reach a room
only through a grant in the registry copy, a guest only a sandbox room. A room the asker may
not see is answered exactly as a room that does not exist.
"""

from __future__ import annotations

from contextlib import ExitStack

from culture_chat.client import ChatError
from culture_chat.person_client import PersonClient
from culture_chat.server.access import Guests
from culture_chat.store import parse_id
from tests.inprocess_support import in_process_node
from tests.person_support import ANN, add_person, agent, grant, open_person, person_node, revoke
from tests.query_support import agent_v2, ask, error_of, items
from tests.server_support import running_node

NOTHING = "thor.01JDQ6X8Z5M3K7P9R2T4V6W8YA.2"
AGENTS = ("thor-alice", "thor-bob", "thor-carol", "thor-dave", "thor-web")


def _world(node, pg_conn, stack: ExitStack) -> dict[str, str]:
    """alice is in `open` and `secret`, bob in `open`, carol in `secret`; ann may see `open`.

    The three agents stay signed in (``stack``), so their presence is what they set.
    """
    rooms = {}
    alice, bob, carol = (
        stack.enter_context(agent(node, f"thor-{n}")) for n in ("alice", "bob", "carol")
    )
    for name in ("open", "secret"):
        rooms[name] = alice.create_room(name, title=name.title())
        alice.join(rooms[name])
    bob.join(rooms["open"])
    carol.join(rooms["secret"])
    alice.post(rooms["open"], "root of open")
    alice.post(rooms["secret"], "root of secret")
    for who, state in ((alice, "online"), (bob, "away"), (carol, "online")):
        who.set_presence(state)
    grant(pg_conn, ANN, rooms["open"])
    return rooms


def test_a_person_is_told_of_the_rooms_it_holds_a_grant_for_and_no_others(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        rooms = _world(node, pg_conn, stack)
        with open_person(node, ANN) as ann:
            found = items(ann, "rooms")
            assert [(r["id"], r["name"], r["joined"]) for r in found] == [
                (rooms["open"], "open", False)
            ]
            ann.join(rooms["open"])
            assert [r["joined"] for r in items(ann, "rooms")] == [True]
            assert rooms["secret"] not in str(items(ann, "rooms"))


def test_members_and_threads_of_a_room_without_a_grant_answer_as_a_room_that_does_not_exist(
    pg_conn, pg_dsn
) -> None:
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        rooms = _world(node, pg_conn, stack)
        with open_person(node, ANN) as ann:
            for kind in ("members", "threads"):
                hidden = error_of(ann, kind, room=rooms["secret"], request="q")
                absent = error_of(ann, kind, room=NOTHING, request="q")
                assert hidden == absent, kind
                assert hidden["code"] == "not_permitted"


def test_a_query_is_refused_for_the_rooms_a_subscribe_is_refused_for(pg_conn, pg_dsn) -> None:
    """One decision: ``members`` says not_permitted exactly where ``subscribe`` does."""
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        rooms = _world(node, pg_conn, stack)
        with open_person(node, ANN) as ann:
            ann.join(rooms["open"])
            for room in (rooms["open"], rooms["secret"], NOTHING):
                try:
                    ann.subscribe([room])
                    subscribe_refused = False
                except ChatError as err:
                    subscribe_refused = err.code == "not_permitted"
                try:
                    ask(ann, "members", room=room)
                    queried = False
                except ChatError as err:
                    queried = err.code == "not_permitted"
                assert subscribe_refused == queried, room


def test_a_person_reads_the_members_and_threads_of_a_room_it_may_see(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        rooms = _world(node, pg_conn, stack)
        with open_person(node, ANN) as ann:  # a grant is enough: it need not have joined
            who = {m["participant"]["id"] for m in items(ann, "members", room=rooms["open"])}
            assert who == {"thor-alice", "thor-bob"}
            texts = items(ann, "threads", room=rooms["open"])
            assert len(texts) == 1
            assert texts[0]["replies"] == 0


def test_presence_names_only_those_who_share_a_room_the_person_may_reach(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        rooms = _world(node, pg_conn, stack)
        with open_person(node, ANN) as ann:
            ann.join(rooms["open"])
            ann.set_presence("online")
            seen = {
                (p["participant"].get("id") or p["participant"]["email"]): p["state"]
                for p in items(ann, "presence")
            }
            # carol shares only `secret` with alice: ann has no grant there, and no room with carol
            assert seen == {"thor-alice": "online", "thor-bob": "away", ANN: "online"}


def test_a_person_who_joined_nothing_sees_only_itself_in_presence(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        _world(node, pg_conn, stack)
        with open_person(node, ANN) as ann:
            ann.set_presence("away")
            assert [p["participant"]["email"] for p in items(ann, "presence")] == [ANN]


def test_a_removed_grant_removes_the_room_from_every_answer(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        rooms = _world(node, pg_conn, stack)
        with open_person(node, ANN) as ann:
            ann.join(rooms["open"])
            assert items(ann, "rooms")
            assert items(ann, "members", room=rooms["open"])
        revoke(pg_conn, ANN, rooms["open"])
        with open_person(node, ANN) as ann:  # its sign-in read the registry after revoke
            assert items(ann, "rooms") == []
            assert error_of(ann, "members", room=rooms["open"])["code"] == "not_permitted"
            assert error_of(ann, "threads", room=rooms["open"])["code"] == "not_permitted"
            assert [p["participant"] for p in items(ann, "presence")] == []


def test_a_personal_agent_is_held_to_its_persons_grants(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with (
        ExitStack() as stack,
        person_node(pg_dsn, agents=AGENTS, owners={"thor-dave": ANN}) as node,
    ):
        rooms = _world(node, pg_conn, stack)
        with open_person(node, ANN):  # its sign-in reads the registry after the grant
            pass
        dave = stack.enter_context(agent_v2(node, "thor-dave"))
        dave.join(rooms["open"])
        dave.set_presence("online")
        assert [r["id"] for r in items(dave, "rooms")] == [rooms["open"]]
        assert error_of(dave, "members", room=rooms["secret"])["code"] == "not_permitted"
        assert error_of(dave, "threads", room=NOTHING)["code"] == "not_permitted"
        who = {p["participant"]["id"] for p in items(dave, "presence")}
        assert who == {"thor-alice", "thor-bob", "thor-dave"}  # not carol, who is only in secret


def test_a_personal_agent_on_a_node_with_no_database_reaches_no_room() -> None:
    with running_node(owners={"thor-bob": ANN}) as node:
        with agent(node, "thor-alice") as alice:
            room = alice.create_room("open")
            alice.join(room)
        with agent_v2(node, "thor-bob") as bob:
            assert items(bob, "rooms") == []
            assert error_of(bob, "members", room=room)["code"] == "not_permitted"


def test_an_agent_with_no_owner_sees_every_room_the_node_holds(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        rooms = _world(node, pg_conn, stack)
        with agent_v2(node, "thor-carol") as carol:
            assert {r["id"] for r in items(carol, "rooms")} == set(rooms.values())


def test_only_an_agent_with_no_owner_may_ask_for_the_peers(pg_conn, pg_dsn) -> None:
    add_person(pg_conn, ANN)
    with person_node(pg_dsn, agents=AGENTS, owners={"thor-dave": ANN}) as node:
        with open_person(node, ANN) as ann:
            assert error_of(ann, "peers", request="p")["code"] == "not_permitted"
            assert ask(ann, "rooms")["frame"] == "rooms_page"  # the session goes on
        with agent_v2(node, "thor-dave") as dave:  # a personal agent is held to its person
            assert error_of(dave, "peers")["code"] == "not_permitted"
        with agent_v2(node, "thor-alice") as alice:
            assert ask(alice, "peers") == {"frame": "peers_page", "peers": []}


def test_a_guest_may_ask_no_query_whatever_its_sandbox() -> None:
    guests = Guests(people={"gus@example.com"}, sandbox=set())
    with in_process_node([("gus@example.com", "approved", None)], guests=guests) as node:
        with PersonClient.connect_person(
            "thor-web", node.secrets["thor-web"], "gus@example.com", socket_path=node.socket
        ) as gus:
            for kind in ("rooms", "presence", "peers"):
                assert error_of(gus, kind)["code"] == "not_permitted", kind
            assert error_of(gus, "members", room=NOTHING)["code"] == "not_permitted"
            assert error_of(gus, "threads", room=NOTHING)["code"] == "not_permitted"


def test_a_person_finds_its_one_room_among_many_it_may_not_see(pg_conn, pg_dsn) -> None:
    """The scan passes more rooms than one chunk, and the cursor is never a hidden room's."""
    add_person(pg_conn, ANN)
    with ExitStack() as stack, person_node(pg_dsn, agents=AGENTS) as node:
        alice = stack.enter_context(agent(node, "thor-alice"))
        hidden = [alice.create_room(f"h{n:03d}") for n in range(520)]
        mine = alice.create_room("mine")
        later = alice.create_room("later")
        grant(pg_conn, ANN, mine)
        grant(pg_conn, ANN, later)
        with open_person(node, ANN) as ann:
            first = ask(ann, "rooms", limit=1)
            assert [r["id"] for r in first["rooms"]] == [mine]
            assert first["next"].endswith(
                f".{parse_id(mine).seq:016d}"
            )  # `mine`'s key, not a hidden room's
            second = ask(ann, "rooms", limit=1, after=first["next"])
            assert [r["id"] for r in second["rooms"]] == [later]
            assert "next" not in second
            assert all(r["id"] not in hidden for p in (first, second) for r in p["rooms"])
