"""The routes, and the checks every personal request passes before its handler runs.

Each module of ``culture_chat.web.routes`` holds a list ``ROUTES`` of :class:`Route`; the app
finds them all, so a new page is a new module there and nothing here changes. For a personal
route, in this order and before anything reaches the node or the database:

1. the guard (``guard.py``): the Host, and for a change or a stream also the Origin, must be the
   page's own name;
2. sign-in must be on (the operator's configuration);
3. the request must carry the proxy's statement of the user (``identity.py``);
4. unless the route signs in, the session cookie must name a live session (``sessions.py``)
   made for that same login; under another login the session is ended and refused.

A handler gets a :class:`Context` and returns a :class:`~culture_chat.web.response.Response` or
a :class:`Streaming`; it raises :class:`Refused` to answer with a refusal.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from culture_chat.aio_client import AsyncSession, NodeError
from culture_chat.db import Unavailable
from culture_chat.web import guard, weblog
from culture_chat.web.compaction import Compaction
from culture_chat.web.config import WebConfig
from culture_chat.web.httpio import Request
from culture_chat.web.identity import PROOF, NoIdentity, stated_login
from culture_chat.web.limits import SignInLimit
from culture_chat.web.people import People
from culture_chat.web.response import Response, clear_cookie, cookie_value, refusal
from culture_chat.web.sessions import Session

#: The node's refusals of a person's session: the person is not (or no longer) approved. At the
#: hello, ``not_permitted`` means the web account lost its mark: no person can be signed in.
NOT_APPROVED = ("unauthenticated", "suspended")
#: Seconds a browser is told to wait after ``database_unavailable``.
DATABASE_RETRY = 5
#: How the node's refusal of a request maps onto an HTTP status.
NODE_STATUS = {
    "not_permitted": 403,
    "unknown_room": 404,
    "not_member": 409,
    "thread_closed": 409,
    "archived": 409,
    "invalid": 400,
    "too_large": 413,
}


class Refused(Exception):
    """A handler's refusal: the response to send instead."""

    def __init__(self, response: Response):
        super().__init__(response.status)
        self.response = response


@dataclass
class Streaming:
    """A response written by ``run(writer)`` after its head (an event stream)."""

    response: Response
    run: Callable[[Any], Awaitable[None]]


Handler = Callable[["Context"], "Awaitable[Response | Streaming] | Response"]


@dataclass(frozen=True)
class Route:
    methods: tuple[str, ...]
    path: str
    handler: Handler
    #: Personal routes pass the guard, the proof and (unless ``signs_in``) the session.
    personal: bool = True
    #: An event stream: the guard asks for Origin whatever the method.
    stream: bool = False
    #: The sign-in route itself: no session is needed yet.
    signs_in: bool = False


@dataclass
class Context:
    app: App
    request: Request
    login: str = ""
    session: Session | None = None
    headers: list[tuple[str, str]] = field(default_factory=list)

    @property
    def config(self) -> WebConfig:
        return self.app.config

    async def node(self) -> AsyncSession:
        """The person's node session; a refusal when the node no longer accepts the person."""
        try:
            return await self.app.people.session(self.login)
        except NodeError as err:
            raise Refused(await self.app.node_refusal(self, err, opening=True)) from None

    def refuse_node(self, err: NodeError) -> Response:
        """The refusal for a request the node turned down (its code, never the person)."""
        if err.code in ("closed", "timeout"):
            return refusal(503, "node_unavailable", "the chat node did not answer; try again")
        return refusal(NODE_STATUS.get(err.code, 403), err.code)


def database_refusal(path: str) -> Response:
    """``503 database_unavailable``: JSON for the API, a page a person can read otherwise."""
    refused = refusal(
        503, "database_unavailable", "the chat's database did not answer; try again in a moment"
    )
    refused.headers.append(("Retry-After", str(DATABASE_RETRY)))
    if path.startswith("/api/"):
        return refused
    from culture_chat.web.pages.requests import as_page

    return as_page(refused)


def find_routes() -> list[Route]:
    """Every ``ROUTES`` of every module of ``culture_chat.web.routes``."""
    from culture_chat.web import routes

    found: list[Route] = []
    for info in sorted(pkgutil.iter_modules(routes.__path__), key=lambda i: i.name):
        module = importlib.import_module(f"{routes.__name__}.{info.name}")
        found.extend(getattr(module, "ROUTES", ()))
    return found


class App:
    def __init__(
        self,
        config: WebConfig,
        people: People | None,
        sessions: Any | None,
        compaction: Compaction | None = None,
        embed_config: Path | None = None,
    ):
        self.config, self.people, self.sessions = config, people, sessions
        #: Budgets and the operator's ask (``compaction.py``); ``None``: the page offers no ask.
        self.compaction = compaction
        #: The embed program's ``embed.json``, whose model the drawing reads (``vectors.py``);
        #: ``None``: the default model.
        self.embed_config = embed_config
        self.sign_ins = SignInLimit()
        self.routes: dict[str, list[Route]] = {}
        for route in find_routes():
            self.routes.setdefault(route.path, []).append(route)

    async def dispatch(self, request: Request) -> Response | Streaming:
        """Answer one request, and write its line to the log (``weblog.py``)."""
        started = time.monotonic()
        ctx = Context(self, request)
        try:
            result = await self._dispatch(request, ctx)
        except BaseException:  # the server answers 500; the line says which request it was
            weblog.request(request.method, request.path, 500, started, ctx.login)
            raise
        status = result.status if isinstance(result, Response) else result.response.status
        weblog.request(request.method, request.path, status, started, ctx.login)
        return result

    async def _dispatch(self, request: Request, ctx: Context) -> Response | Streaming:
        candidates = self.routes.get(request.path)
        if not candidates:
            return refusal(404, "not_found")
        method = "GET" if request.method == "HEAD" else request.method
        route = next((r for r in candidates if method in r.methods), None)
        if route is None:
            allowed = sorted({m for r in candidates for m in r.methods})
            response = refusal(405, "method_not_allowed")
            response.headers.append(("Allow", ", ".join(allowed)))
            return response
        try:
            if route.personal:
                await self._admit(route, ctx)
            result = route.handler(ctx)
            if inspect.isawaitable(result):  # a handler with nothing to wait for is plain
                result = await result
        except Refused as refused:
            result = refused.response
        except Unavailable:  # the database is away: said at once, and the browser session stays
            result = database_refusal(request.path)
        if isinstance(result, Response):
            result.headers.extend(ctx.headers)
        else:
            result.response.headers.extend(ctx.headers)
        return result

    async def _admit(self, route: Route, ctx: Context) -> None:
        wrong = guard.refusal_for(ctx.request, self.config, stream=route.stream)
        if wrong is not None:
            raise Refused(wrong)
        if not self.config.sign_in_on or self.people is None or self.sessions is None:
            raise Refused(refusal(403, "sign_in_off", "sign-in is not turned on"))
        try:
            ctx.login = stated_login(ctx.request)
        except NoIdentity as err:
            raise Refused(refusal(401, "no_identity", str(err))) from None
        if route.signs_in:
            return
        session_id = cookie_value(ctx.request.header("cookie"))
        session = await self.sessions.lookup(session_id) if session_id else None
        if session is None:
            if session_id:
                ctx.headers.append(clear_cookie())
            raise Refused(refusal(401, "signed_out", "sign in again"))
        if session.email != ctx.login:
            await self.end_session(session)
            ctx.headers.append(clear_cookie())
            raise Refused(refusal(401, "wrong_person", "this session was made for someone else"))
        ctx.session = session

    async def end_session(self, session: Session) -> None:
        """End one browser session: its row, and the streams opened under it."""
        await self.sessions.end(session.id_hash)
        if self.people is not None:
            self.people.end_streams(session.email, session.id_hash)

    async def node_refusal(
        self, ctx: Context, err: NodeError, *, opening: bool = False
    ) -> Response:
        """The node refused: the person is not approved (the browser session ends), the node
        is not reachable (it stays), or it refused one request (its code)."""
        if err.code in NOT_APPROVED or (opening and err.code == "not_permitted"):
            if ctx.session is not None:
                await self.end_session(ctx.session)
                ctx.headers.append(clear_cookie())
            return refusal(403, "not_approved", "this person may not use the chat now")
        return ctx.refuse_node(err)


def me(ctx: Context) -> dict[str, str]:
    """Who the request is signed in as (the body of ``/api/me`` and of a sign-in)."""
    return {"person": ctx.login, "proof": PROOF}
