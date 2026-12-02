# The web program (`culture-chat web`)

Status: the transport and sign-in are built (D3 part two, task t8): the
program, its Unix socket, the private network proof, sessions, the
Origin and Host guard, the security headers, and the routes that prove the
transport. The pages themselves are later work (planned, the next task). It
follows design record Decisions 2, 3 and 6 (culture-agents
`docs/d3/part-two-design.md`) and the owner's answers to q7 to q9 of the part
two spec.

## What it is

A third program beside the node and the bridge, in its own package
`culture_chat/web/`, which imports nothing from the node (`server`,
`federation`, `store`, `bridge`; `tests/test_web_boundaries.py` checks it
in a fresh process). It speaks HTTP/1.1, written on the standard library's
asyncio (no framework, no new dependency, no HTTP client), and is a client of
the node's Unix socket through `culture_chat/aio_client.py`, a client that does
not block, written beside the blocking `client.py`.

## The request path

1. The private network's HTTPS proxy on the machine (`tailscale serve` with a
   `unix:` target) forwards the browser's request to the program's socket and
   adds `Tailscale-User-Login`.
2. `listen.py`: the socket is mode 0600 in a directory of mode 0700 owned by
   the program's user; a wider directory stops the start. No TCP listener.
3. `server.py`: one request per connection (`Connection: close`), at most 512
   connections at once.
4. `httpio.py`: the request is read with bounds and a 10-second deadline;
   smuggling shapes are refused.
5. `app.py`: the route is found; for a personal route the guard (`guard.py`)
   checks Host, and for a change or a stream Origin too, before anything else.
6. Sign-in must be on; the proxy's login is read (`identity.py`).
7. The session cookie is looked up by its hash (`sessions.py`, in a worker
   thread) and must belong to that login.
8. The handler (`routes/`) asks the person's node session (`people.py`),
   opened as `hello.person` through the web account, proof `private_network`.
9. The node decides what the person may see and do, and answers.
10. The response carries the security headers (`response.py`) and the
    connection closes; an event stream stays open and is fed from the session.

## Sign-in (private network proof only)

Off until the operator turns it on in the configuration (`proof:
"private_network"`). When on, a request without `Tailscale-User-Login` is
refused (401 `no_identity`). The login is lower-cased; whether it is an
approved person is the node's decision at `hello.person`: the web program reads
no people and no grants (403 `not_approved` otherwise). The password proof,
its store and mail are D6 (planned); the program opens no HTTP client.

Sessions: `POST /api/session` makes one. The cookie `__Host-culture-chat-session`
holds 32 random bytes and is `HttpOnly; Secure; SameSite=Lax; Path=/`; only
its SHA-256 is stored, in `web_sessions`. A session is refused (and its row
removed) after 7 days without a request or 30 days after it was made, and
removed at sign-out (`POST /api/session/end`). It is bound to its login: a
request whose header names another login is refused (401 `wrong_person`) and
the session ended.

## The guard

The proof is ambient, so SameSite is not relied on:

- every non-GET/HEAD request and every event stream needs `Origin:
  https://<public_name>` and `Host: <public_name>` exactly (403 `wrong_origin`
  or `wrong_host`); a missing Origin is a refusal and Referer is never read;
- every other personal request needs that Host (DNS rebinding);
- `/health` answers under any Host and says nothing personal.

All of it runs before the cookie is looked up and before the node is asked.

## Headers on every response

`Content-Security-Policy: default-src 'none'; script-src 'self'; style-src
'self'; img-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors
'none'; base-uri 'none'; form-action 'self'` (no inline script; fonts from the
page itself, Decision 6), `X-Content-Type-Options: nosniff`, `Referrer-Policy:
no-referrer`, `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy` and
`Cross-Origin-Resource-Policy: same-origin`, `Cache-Control: no-store`.

## Routes

| Route | What |
| --- | --- |
| `GET /health` | `{"ok": true}`; nothing personal |
| `POST /api/session` | sign in; `{"person", "proof"}` and the cookie |
| `POST /api/session/end` | sign out |
| `GET /api/me` | `{"person", "proof"}` |
| `GET /api/rooms` | the node's `rooms` query on the person's session: `{"rooms": [...]}`; each room carries `writable`, whether the person may post in it (false for a read-only grant), so a page can hide the composer |
| `POST /api/messages` | JSON `{"room", "text", "thread"?, "reply_to"?}`; `{"id"}`; into a room the person may only read, 403 `{"error": "not_permitted", "detail": "this grant is read-only: ..."}` |
| `GET` or `POST /api/events` | the page's one event stream |

A refusal is `{"error": <code>, "detail"?: <text>}`; a node refusal passes the
node's code (`not_permitted` 403, `unknown_room` 404, `not_member` 409, ...).

## The event stream and a slow reader

One stream per page, whatever number of rooms: the person's one node session
is subscribed to live events of every room the person may reach, and each page
reads it through its own bounded buffer (`stream_buffer`, default 1 MiB). The
stream starts with `retry: 3000` and `event: ready`; each event is `id:
<position>`, `event: chat`, `data: <the node's event frame>`; a comment every
15 seconds keeps it open.

A page that stops reading never holds anyone back: the node session hands each
event to every stream without waiting, and a stream past its buffer is closed
at once (its connection aborted). **What the browser sees:** the stream ends;
`EventSource` reconnects after 3 seconds and the new stream starts with `ready`,
when the page reloads what it shows. Events between the two are not replayed
(planned: replay by position). A person holds at most 8 streams; a ninth ends
the oldest. `POST /api/events` gives the same stream to `fetch`, which always
sends Origin (a same-origin `EventSource` GET may not; NOT VERIFIED in a real
browser).

## The interface for the pages (next task)

- Add a module under `culture_chat/web/routes/` with `ROUTES = [Route(...)]`
  (`app.Route(methods, path, handler, personal=True, stream=False,
  signs_in=False)`); `app.find_routes` picks it up, nothing else changes.
- A handler is `async def handler(ctx: app.Context) -> Response | Streaming`.
  `ctx.login` is the person, `ctx.session` the browser session,
  `await ctx.node()` the person's `aio_client.AsyncSession` (`rooms`, `query`,
  `send`, `post`, `join`, `subscribe`); raise `app.Refused(response)` to refuse,
  and turn a `NodeError` into `await ctx.app.node_refusal(ctx, err)`.
- Responses: `response.json_response`, `response.refusal`, `response.Response`
  (with `content_type`) for a page, script or stylesheet; the security headers
  are added for you. A static file route can be `personal=False` (it then skips
  the guard, the proof and the session; nothing personal may be in it).
- The guard, the proof and the session check are not the handler's job.
- `peers` may be asked only by an agent session with no owner: open one with
  `AsyncSession.open(socket, account, credential)` (no `person`), never through
  a person's session.

## Configuration and service

`<state>/web.json` (see `culture-chat explain web`); the account and its secret
come from `<state>/web.env` (`CULTURE_CHAT_AGENT`, `CULTURE_CHAT_CREDENTIAL`),
the database from `<state>/db.env`. The unit is in [`service.md`](service.md).

## NOT VERIFIED

Only a real proxy and a real phone can show: that `tailscale serve` forwards to
the socket with the user statement and the original Host, replaces a forged
statement and adds none for a tagged device; how it treats a long-lived event
stream (and whether it speaks HTTP/2 to the browser); that a browser's
same-origin `EventSource` sends Origin; an event seen on a phone within 2
seconds. That another local user's connection is refused is the kernel's
file-mode check; no test runs as a second user.

## A person removed while a request is in flight

When the node stops approving a person it closes that person's node session. A request of
theirs that is in flight at that moment is answered 503 `node_unavailable` once; the next
request opens a new node session, the node refuses it, and the browser session is ended with
403 `not_approved`. No request after the node's refusal is served.
