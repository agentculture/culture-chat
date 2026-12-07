"""The pages: the rooms a person may see, a room, a thread, posting, and text shown as text.

Every test runs a real node with a database and a real ``culture-chat web`` process; the pages
are asked for as a browser asks for them (``tests/page_support.py``), and the assertions read
the bytes the program answered.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from culture_chat.web.response import CSP
from tests.page_support import HTML_TYPE, form, forms, markup, page
from tests.person_support import ANN, BEN, add_person, agent, grant, room_with
from tests.web_support import call, sign_in, web_on_node

SCRIPT = "<script>window.__pwned=1</script>"
HANDLER = '<img src=x onerror="window.__pwned=2">'
JS_LINK = '<a href="javascript:window.__pwned=3">click</a>'
BARE_JS = "javascript:window.__pwned=4"
ENTITY = "&lt;script&gt;window.__pwned=5&lt;/script&gt; &#60;b&#62;bold&#60;/b&#62;"
LONG = "W" * 6000
PAYLOADS = (SCRIPT, HANDLER, JS_LINK, BARE_JS, ENTITY, LONG)


def _room_target(room: str) -> str:
    return f"/room?id={room}"


def test_a_person_with_a_grant_for_one_room_sees_that_room_and_no_other(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        hidden = alice.create_room("hidden-room")
        other = alice.create_room("other-room")
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        resp = page(web, "/", ANN, cookie)
        assert resp.status == 200
        assert resp.header("Content-Type") == HTML_TYPE
        text = resp.body.decode()
        assert "general" in text
        assert room in text
        for absent in ("hidden-room", "other-room", hidden, other):
            assert absent not in text
        # a room it may not see is answered as a room that does not exist
        refused = page(web, _room_target(hidden), ANN, cookie)
        missing = page(web, _room_target("thor.0" + "A" * 25 + ".9"), ANN, cookie)
        assert refused.status == 404
        assert missing.status == 404
        assert refused.body == missing.body
        assert "hidden-room" not in refused.body.decode()


def test_joined_and_joinable_rooms_are_told_apart_and_a_room_can_be_joined(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        second = alice.create_room("second")
        add_person(pg_conn, ANN, rooms=(room, second))
        cookie = sign_in(web, ANN)
        assert form(web, "/join", ANN, cookie, {"room": room}).status == 303
        listing = markup(page(web, "/", ANN, cookie))
        joined = [a for a in listing.all("a") if a.get("data-joined") == "yes"]
        joinable = [a for a in listing.all("a") if a.get("data-joined") == "no"]
        assert [a["href"] for a in joined] == [_room_target(room)]
        assert [a["href"] for a in joinable] == [_room_target(second)]
        # the page of a room not joined offers to join it, not a composer
        before = markup(page(web, _room_target(second), ANN, cookie))
        assert [f["action"] for f in forms(before)] == ["/join"]
        resp = form(web, "/join", ANN, cookie, {"room": second})
        assert resp.status == 303
        assert resp.header("Location") == _room_target(second)
        after = markup(page(web, _room_target(second), ANN, cookie))
        assert "/post" in [f["action"] for f in forms(after)]
        assert [a.get("id") for a in after.all("textarea")] == ["composer-text"]
        labels = [a for a in after.all("label") if a.get("for") == "composer-text"]
        assert len(labels) == 1


def test_a_plain_form_post_works_without_script(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        alice.subscribe(rooms=[room])
        resp = form(web, "/post", ANN, cookie, {"room": room, "text": "from a form"})
        assert resp.status == 303
        assert resp.header("Location") == _room_target(room)
        found = alice.wait_for(lambda f: f["event"]["data"].get("text") == "from a form")
        assert found["event"]["sender"] == {"kind": "person", "email": ANN}
        assert "from a form" in markup(page(web, _room_target(room), ANN, cookie)).joined()
        # the page's Origin is needed: another site's form is refused before the node
        evil = form(
            web, "/post", ANN, cookie, {"room": room, "text": "x"}, origin="https://evil.example"
        )
        assert evil.status == 403
        no_origin = form(web, "/post", ANN, cookie, {"room": room, "text": "x"}, origin=None)
        assert no_origin.status == 403
        empty = form(web, "/post", ANN, cookie, {"room": room, "text": ""})
        assert empty.status == 400
        assert empty.header("Content-Type") == HTML_TYPE


def test_a_thread_is_shown_and_replied_to(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        root = alice.post(room, "the root of a thread")
        alice.post(room, "an agent's reply", thread=root)
        resp = form(
            web, "/post", ANN, cookie, {"room": room, "text": "a person's reply", "thread": root}
        )
        assert resp.status == 303
        location = urlsplit(resp.header("Location"))
        assert location.path == "/thread"
        assert parse_qs(location.query) == {"room": [room], "root": [root]}
        thread = page(web, f"/thread?room={room}&root={root}", ANN, cookie)
        assert thread.status == 200
        text = markup(thread).joined()
        for wanted in ("the root of a thread", "an agent's reply", "a person's reply"):
            assert wanted in text
        composer = [f for f in forms(markup(thread)) if f["action"] == "/post"]
        assert composer[-1]["fields"] == {"room": room, "thread": root}
        # the room shows the root with its count of replies, not the replies
        room_page = markup(page(web, _room_target(room), ANN, cookie))
        assert "the root of a thread" in room_page.joined()
        assert "a person's reply" not in room_page.joined()
        assert "2 replies" in room_page.joined()
        # the list of threads names it
        threads = markup(page(web, f"/threads?room={room}", ANN, cookie))
        assert f"/thread?room={room}&root={root}" in [a.get("href") for a in threads.all("a")]


def test_markup_in_a_message_is_shown_as_text_and_the_policy_allows_no_inline_script(
    pg_conn, pg_dsn
) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        for text in PAYLOADS:  # person-originated, through the real node
            resp = call(web, "POST", "/api/messages", ANN, cookie, {"room": room, "text": text})
            assert resp.status == 200, resp.body
            alice.post(room, "agent: " + text)  # agent-originated
        resp = page(web, _room_target(room), ANN, cookie)
        assert resp.status == 200
        policy = resp.header("Content-Security-Policy")
        assert policy == CSP
        assert "unsafe-inline" not in policy
        assert "unsafe-eval" not in policy
        assert "script-src 'self'" in policy
        parsed = markup(resp)
        scripts = parsed.all("script")
        assert len(scripts) == 1
        assert scripts[0]["src"].startswith("/static/")
        assert scripts[0]["type"] == "module"
        for tag, attrs in parsed.tags:
            assert not [name for name in attrs if name.lower().startswith("on")], (tag, attrs)
            href = attrs.get("href")
            if href is not None:
                assert href.startswith(("/", "#", "https://", "http://")), (tag, href)
            assert "style" not in attrs, tag
        assert all(tag != "img" for tag, _ in parsed.tags)
        text = parsed.joined()
        for payload in PAYLOADS:
            assert payload in text
            assert "agent: " + payload in text
        body = resp.body
        assert b"&amp;lt;script&amp;gt;" in body
        assert body.count(b"<script") == 1
        assert b'href="javascript:' not in body.lower()


def test_a_page_without_a_session_offers_sign_in_and_the_form_signs_in(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        _alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        resp = page(web, _room_target(room), ANN, None)
        assert resp.status == 200
        parsed = markup(resp)
        assert "general" not in resp.body.decode()  # nothing of the room before sign-in
        sign = [f for f in forms(parsed) if f["action"] == "/sign-in"]
        assert sign[0]["fields"] == {"next": _room_target(room)}
        signed = form(web, "/sign-in", ANN, None, {"next": _room_target(room)})
        assert signed.status == 303
        assert signed.header("Location") == _room_target(room)
        cookie = [v for v in signed.all("Set-Cookie") if v.startswith("__Host-")]
        assert len(cookie) == 1
        # a next page that is not one of the pages is never followed
        for bad in ("//evil.example/", "https://evil.example/", "/\\evil", "/api/me"):
            other = form(web, "/sign-in", ANN, None, {"next": bad})
            assert other.status == 303
            assert other.header("Location") == "/"


def test_a_person_not_approved_gets_a_page_that_says_so(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        add_person(pg_conn, BEN, state="invited")
        resp = form(web, "/sign-in", BEN, None, {"next": "/"})
        assert resp.status == 403
        assert resp.header("Content-Type") == HTML_TYPE
        assert resp.header("Set-Cookie") is None
        assert "may not use the chat" in markup(resp).joined()


def test_who_is_here_and_the_member_count_are_shown(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        bob = agent(node, "thor-bob")
        bob.join(room)
        bob.set_presence("online", status="reviewing")
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        text = markup(page(web, _room_target(room), ANN, cookie)).joined()
        assert "3 members" in text
        assert "thor-bob" in text
        assert "reviewing" in text


def test_a_person_with_a_read_only_grant_is_shown_no_composer(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        add_person(pg_conn, ANN)
        grant(pg_conn, ANN, room, "read")
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        root = alice.post(room, "a root a reader may read")
        for target in (_room_target(room), f"/thread?room={room}&root={root}"):
            shown = markup(page(web, target, ANN, cookie))
            assert "a root a reader may read" in shown.joined()
            assert "You may read this room, not post in it." in shown.joined()
            assert [f for f in forms(shown) if f["action"] == "/post"] == []
            slot = [d for d in shown.all("div") if d.get("id") == "post"]
            assert [d.get("data-post") for d in slot] == ["read"]
            assert shown.all("body")[0].get("data-post") == "read"
        assert "Open the thread" in markup(page(web, _room_target(room), ANN, cookie)).joined()
        assert (
            "Reply in a thread" not in markup(page(web, _room_target(room), ANN, cookie)).joined()
        )
        # the same pages keep the composer for a person who may write
        add_person(pg_conn, BEN, rooms=(room,))
        writer = sign_in(web, BEN)
        form(web, "/join", BEN, writer, {"room": room})
        for target in (_room_target(room), f"/thread?room={room}&root={root}"):
            shown = markup(page(web, target, BEN, writer))
            assert len([f for f in forms(shown) if f["action"] == "/post"]) == 1
            assert "You may read this room" not in shown.joined()
            slot = [d for d in shown.all("div") if d.get("id") == "post"]
            assert [d.get("data-post") for d in slot] == ["write"]
            assert shown.all("body")[0].get("data-post") is None


def test_a_closed_thread_has_a_line_in_the_composers_place(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        form(web, "/join", ANN, cookie, {"room": room})
        root = alice.post(room, "a root whose thread is closed")
        alice.close_thread(room, root)
        shown = markup(page(web, f"/thread?room={room}&root={root}", ANN, cookie))
        assert "This thread is closed: no reply can be posted." in shown.joined()
        assert [f for f in forms(shown) if f["action"] == "/post"] == []
        slot = [d for d in shown.all("div") if d.get("id") == "post"]
        assert [d.get("data-post") for d in slot] == ["closed"]
