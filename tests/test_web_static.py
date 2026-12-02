"""The pages' script, stylesheet and icon: served by the web program itself, from the package.

Same origin only, the right content type, ``nosniff``, never cached (``no-store``, and a path
that changes with the files' content), and nothing personal: no session or proof is needed.
The event stream has one way in, ``POST``.
"""

from __future__ import annotations

from pathlib import Path

import culture_chat.web
from tests.page_support import markup, page
from tests.person_support import ANN, add_person, room_with
from tests.web_support import Stream, build, call, exchange, person_headers, sign_in, web_on_node

STATIC = Path(culture_chat.web.__file__).parent / "static"
SVG_NS = "http://www.w3.org/2000/svg"
TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}


def _static_paths(parsed) -> list[str]:
    found = [a["src"] for a in parsed.all("script")]
    found += [a["href"] for a in parsed.all("link")]
    return found


def test_the_pages_files_are_served_with_their_types_and_never_cached(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        _alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        parsed = markup(page(web, "/", ANN, cookie))
        paths = _static_paths(parsed)
        assert len(paths) == 3  # the script, the stylesheet, the icon
        for path in paths:
            assert path.startswith("/static/")
            # asked for with no proof, no cookie and any Host: nothing personal is in it
            raw = build("GET", path, [("Host", "anything")])
            resp = exchange(web.socket, raw)
            assert resp.status == 200, path
            suffix = Path(path).suffix
            assert resp.header("Content-Type") == TYPES[suffix]
            assert resp.header("X-Content-Type-Options") == "nosniff"
            assert resp.header("Cache-Control") == "no-store"
            assert resp.header("Set-Cookie") is None
        # every module the script imports is served under the same versioned directory
        js_files = sorted(p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*.js"))
        version_dir = paths[0][: paths[0].index("/js/")]
        for name in js_files:
            resp = exchange(web.socket, build("GET", f"{version_dir}/{name}", [("Host", "x")]))
            assert resp.status == 200, name
        assert exchange(web.socket, build("GET", "/static/nothing.js", [("Host", "x")])).status == (
            404
        )


def test_the_static_path_changes_when_a_file_changes() -> None:
    from culture_chat.web import assets

    first = assets.version_of({"js/main.js": b"one", "app.css": b"x"})
    second = assets.version_of({"js/main.js": b"two", "app.css": b"x"})
    assert first != second
    assert len(first) >= 12


def test_no_static_file_holds_inline_handlers_or_external_urls() -> None:
    for path in STATIC.rglob("*"):
        if path.is_dir():
            continue
        if path.parent.name == "vendor":  # cited unchanged at a pinned version (its PROVENANCE)
            if path.suffix == ".js":
                code = path.read_text("utf-8")
                assert "innerHTML" not in code, path
                assert "eval(" not in code, path
            continue
        text = path.read_text("utf-8").replace(SVG_NS, "")
        assert "http://" not in text, path
        assert "https://" not in text, path
        assert "innerHTML" not in text, path
        assert "eval(" not in text, path
        assert "var " not in text, path


def test_the_event_stream_has_one_way_in_post(pg_conn, pg_dsn) -> None:
    with web_on_node(pg_dsn) as (node, web, _):
        _alice, room = room_with(node)
        add_person(pg_conn, ANN, rooms=(room,))
        cookie = sign_in(web, ANN)
        resp = exchange(web.socket, build("GET", "/api/events", person_headers(ANN, cookie)))
        assert resp.status == 405
        assert resp.header("Allow") == "POST"
        stream = Stream(web, ANN, cookie)
        try:
            assert stream.head() == 200
            assert stream.next()[0] == "ready"
        finally:
            stream.close()
        assert call(web, "GET", "/api/me", ANN, cookie).status == 200
