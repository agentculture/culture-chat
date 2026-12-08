# The web program (`culture-chat web`)

Status: a room's load and its compaction marker are built (task t15, [below](#the-load-and-compaction)). The drawing of a room is built (task t14, [below](#the-drawing)). The transport and sign-in are built (D3 part two, task t8): the
program, its Unix socket, the private network proof, sessions, the
Origin and Host guard, the security headers, and the routes that prove the
transport. The pages are built (task t9, [below](#the-pages)), checked in a
headless Chrome at 390 pixels; nothing of it ran behind the real proxy or on a
real phone (NOT VERIFIED). It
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
   (`--proxy-group` opens it to one named group; see "Who can sign in".)
3. `server.py`: one request per connection (`Connection: close`), at most 512
   connections at once.
4. `httpio.py`: the request is read with bounds and a 10-second deadline;
   smuggling shapes are refused. A request body (a form or the JSON of a
   `POST`) larger than 65,536 bytes is refused with `413 too_large`.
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

Limits: every sign-in attempt costs the node one `hello.person` and, when it
succeeds, one row. So one login may try to sign in (`POST /api/session` or the
`POST /sign-in` form) at most **10 times in any 60 seconds**; past it the
attempt is refused 429 `too_many_sign_ins` with `Retry-After`, before the node
or the database is asked (`culture_chat/web/limits.py`). The count is kept in
the program's memory, for at most 10 000 logins (quiet ones are dropped past
that), and starts again at a restart. A person holds at most **20 live
sessions**: a new one past it ends the oldest (its row and the streams opened
under it).

**Who can sign in.** The proof of the proxy is only that the request arrived on
the program's 0600 Unix socket: the program believes the
`Tailscale-User-Login` header of anything that can connect to that socket. So
any process running as the web program's Unix user can sign in as any
approved person. Agents, harness processes and anything else that runs
untrusted work on the host must not run as that user; give the web program
(and the proxy that forwards to it) a user of its own.

`listen.py` checks only the socket's own directory (a directory, owned by the
program's user, no permission for group or others); it does not walk the
directories above it. A parent that another user may write could replace that
directory, so keep the whole path owned by the program's user or root (the
default, `<state>/web.sock`, is under the state directory, which `service
install --with-web` checks is 0700).

**A proxy that is another user.** The proxy reaches the socket only if the
kernel lets it. A proxy daemon that runs as root with every capability passes
any file mode; one that is confined and may not override file modes (the
Tailscale snap is one: its daemon is root without that capability, and it may
open files only under its own data directory) cannot enter a 0700 directory
of another user or open a 0600 socket, and the page answers 502. For that
case `--proxy-group GROUP` (in a service, `install --web-proxy-group GROUP`
with `--web-socket`) names the one group that may reach the socket: the
directory must exist already (the program never makes it), belong to the
program's user and to that group, and have mode 2750 or 0750 (the group reads
and enters, writes nothing; others get nothing); the socket is made 0660 and
must carry the group, which the directory's setgid bit gives. A directory or
socket that carries an access control list is refused: a list can give a user
outside the group the socket while the mode still reads 2750. For the snap, as root once:

```bash
install -d -o <user> -g root -m 2750 /var/snap/tailscale/common/culture-chat
```

then `service install --with-web --web-socket
/var/snap/tailscale/common/culture-chat/web.sock --web-proxy-group root`, the
proxy's `unix:` target is that path, and `web.json` says `"forwarded_host":
true`. With
this option the proof rests on the group as well as the user: every process
in the group can sign in as any approved person, so name a group that holds
the proxy and nothing else (root's own group holds only what root runs).

## The guard

The proof is ambient, so SameSite is not relied on:

- every non-GET/HEAD request and every event stream needs `Origin:
  https://<public_name>` and `Host: <public_name>` exactly (403 `wrong_origin`
  or `wrong_host`); a missing Origin is a refusal and Referer is never read;
- every other personal request needs that Host (DNS rebinding);
- `/health` answers under any Host and says nothing personal.

"Host" here is the name the browser asked for. By default that is the `Host`
header. With `"forwarded_host": true` in `web.json` it is the proxy's
`X-Forwarded-Host` instead, `Host` is not read, and a request without the
header is refused. `tailscale serve` with a `unix:` target needs the switch:
it sends `Host: localhost` and puts the browser's Host in `X-Forwarded-Host`,
replacing one the browser sent itself (seen on a real machine, 2026-12-03,
Tailscale 1.102). The switch is the operator's statement that the proxy
replaces that header. Leave it off behind a proxy that passes a browser's own
`X-Forwarded-Host` on: a page that reached the proxy under another name can
set the header itself, and the check against DNS rebinding would then pass.

All of it runs before the cookie is looked up and before the node is asked.

## The log

The program writes to stderr (the journal in a service: `journalctl --user -u
culture-chat-web-<node>`), one line each (`culture_chat/web/weblog.py`):

```text
culture-chat web: request method=POST path=/api/messages status=200 ms=12 person=1f3a9c2e
culture-chat web: stream opened person=1f3a9c2e
culture-chat web: event position=322 type=message.post lag_ms=41 person=1f3a9c2e
culture-chat web: stream closed why=replaced seconds=120 events=3 person=1f3a9c2e
```

`lag_ms` is the time from the event's own clock reading to the web program
writing it to the page's connection; it does not include the proxy or the
phone. The reading is taken by the node that made the event: for an event
from another member it also holds the link's delay and the difference between
the two machines' clocks, and can be negative (`-` when there is no reading).
A request the program could not read is `request refused status=400` with no
method or path; a request whose handler failed has its line with status 500.
A stream whose page went away is logged as closed at the next write to it, at
most 15 seconds later (the heartbeat). No line holds a login, a message's
text, a query string, a cookie or a header. `person` is the first 8 hex
digits of the SHA-256 of the login, and `-` when the request named nobody: a
stand-in, not a secret, which anyone who holds the log and can guess a login
can compute. `/health` is not logged. Lines are written by a thread of their
own, so a slow journal never holds a request; when more than 10,000 wait, the
rest are dropped and the next line says how many (`dropped=N`).

**At start.** A database that does not answer yet, or that the node has not
migrated to this release yet, is tried again every second for 30 seconds
(`CULTURE_CHAT_DATABASE_WAIT`, seconds) before the program exits 2; a refusal
that will not pass (a role with more rights, a newer schema) exits at once.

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
| `POST /api/messages` | JSON `{"room", "text", "thread"?, "reply_to"?}`; `{"id"}`; into a room the person may only read, 403 `{"error": "not_permitted", "detail": ...}` with a fixed text of the web program's (never the node's own detail) |
| `POST /api/events` | the page's one event stream (`GET` is `405`) |
| `GET /api/vectors?room=<id>[&since=<cursor>]` | the vectors of the room's messages the person's node session returned: ids and numbers, no text ([below](#the-drawing)) |
| `GET /`, `/room?id=`, `/thread?room=&root=`, `/threads?room=`, `/runs?room=`, `/drawing?room=`, `/compaction?room=&id=` | the pages ([below](#the-pages)) |
| `POST /sign-in`, `/post`, `/join` | the pages' plain forms; `303` back to a page |
| `POST /compact` | the operator's "Compact now", a plain form (`room`): an ask for the compact program, `303` back to the room; `403` for a person `operators` does not name ([below](#the-load-and-compaction)) |
| `GET /static/<version>/<name>` | the stylesheet, scripts and icon; not personal |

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
the page's script opens it again after a growing, jittered wait (1 second,
doubling to 30) and the new stream starts with `ready`, when the page fetches
what it shows again. Events between the two are not replayed (planned: replay
by position). A person holds at most 8 streams; a ninth ends the oldest.

A reader that stops reading never holds its connection: every write of a
stream (its first event included) waits at most 30 seconds for the reader,
and every end of a stream (behind, replaced by a ninth, sign-out, the node
ending the person's session, the browser session's 30 days) aborts its
connection at once, even while a write is waiting
(`tests/test_web_stream_end.py`).

The stream is `POST` only. A same-origin `EventSource` (a `GET`) sends no
Origin header, so it could never pass the guard (seen in headless Chrome 157:
the stream was refused); the `GET` form was removed in t9 so there is one way
in. The page reads the stream with `fetch` and parses the event-stream format
itself (`static/js/sse.js`, `static/js/stream.js`).

## The interface for the pages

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

## The pages

Rendered on the server in Python (`culture_chat/web/pages/`), the standard
library only, no template engine. Every piece of run-, agent- or
person-originated text goes through `culture_chat/web/html.py` where it is
written: escaped as text; a message's `http` and `https` addresses with a host
become links with `rel="noopener noreferrer"`; nothing else (no markdown, no
entity passed through, no other scheme). Run output (a message with `run`, a
`run.notice`) is shown without links.

- `/`: the rooms the person holds a grant for (the node's `rooms` query),
  joined ones and the ones the person may join apart.
- `/room?id=`: the room's top-level messages (the latest 200), each with its
  count of replies, who is here (`presence`) and its member count, the room's
  load, and a marker for each compaction ([below](#the-load-and-compaction)); a
  room not joined offers `Join`. A room the person may not see answers `404` with the
  same page as a room that does not exist.
- `/thread?room=&root=`: the root and its replies, and a composer that replies
  in the thread (none once the thread is closed).
- A person whose grant for the room is read-only (`writable` false) gets no
  composer on the room page or the thread page, and a line saying so; a run's
  question is shown with no answer form (room, thread and runs pages, a
  compaction's original messages, and a question that arrives on the open
  page), and a message nobody answered offers "Open the thread", not "Reply in
  a thread". A question whose thread is closed has no answer form for anyone.
- The composer's place is one element, `#post`, with its state in `data-post`:
  `write`, `read` or `closed` (a closed thread). When the page fetches itself
  again the script replaces it only when the state changed, so a composer that
  stays keeps its draft. A change of grant sends the page no event. The page
  fetches itself again when the person comes back to the tab
  (`visibilitychange`) and when a post is refused with `not_permitted` or
  `thread_closed`, besides every `ready` of the stream; a fetch asked for
  while one is under way is followed by one more. A page that stays in front
  and is never posted from learns of a grant made writable only at its next
  fetch or a reload (stated limit).
- What a fetch replaces: the message list, the room's header, load and side
  parts, and the body of a list page (the rooms, a room's threads, a room's
  runs). The Runs page also fetches itself when a run posts in its room, and a
  room or thread page when a thread of its room closes. A fetch answered `401`,
  `403` or `404` (the room is no longer the person's) loads the address again,
  so the person sees what the server says.
- Text typed and not sent is kept across a fetch (`static/js/drafts.js`): each
  text goes back into the field of the same id (a run question's answer field
  is `answer-<event id>`). A text whose field is gone (the grant became
  read-only, the thread closed) is shown read-only under the page's main
  column, in `#unsent`, so the person can copy it; it stays until the page is
  left.
- `/threads?room=`, `/runs?room=`: the phone's other two tabs: the threads with
  a reply, and each run of the room by its latest post.
- `/drawing?room=`: the room's messages drawn from their vectors
  ([below](#the-drawing)), linked from a joined room's header.
- `/compaction?room=&id=[&after=]`: one compaction of a joined room: its
  compressed text and the original messages of its stretch, 100 at a time
  (`after` names the place the next page starts after).
- A run is a card (the run's id, its state, its text). A question has one
  control: a form that posts an ordinary reply in the run's thread, `reply_to`
  the question. Whether it reaches the run is the run bridge's decision; the page
  never talks to the bridge or the control API.

**History.** The node has no query for a room's messages, so a page reads them
on a second, short-lived node session of the person (`People.reader`):
`subscribe` to the one room after position 0, until `caught_up`, then close
(`culture_chat/web/history.py`). The node applies the grants and membership to
that replay as to live delivery. A page keeps the latest 200 events; the replay
reads the room's whole log, so a page's time grows with the room's history (no
large room was measured).

**Sign-in.** A page asked for without a session shows a sign-in page naming the
login the proxy stated; its form (`POST /sign-in`) makes the session and returns
to the page. With script the form is sent by itself, at most once in 30
seconds, so there is nothing to type.

**Script.** One module (`static/js/main.js`) and its imports, plain JavaScript,
no framework, no build step: the one event stream per page (whatever the
number of rooms listed), new messages added with `textContent` only, a count
"for you" on another room when a message there mentions the person, the page
fetched again on every `ready` (the first and each after a reconnect), the forms
sent to `/api/messages` without leaving the page, Enter to send.

**Without script** every page is readable and every form posts (`/sign-in`,
`/post`, `/join`); what is missing: no live update (reload to see new
messages), times are shown in UTC, no count "for you", and sign-in needs one tap.

**Files.** The stylesheet, scripts and icon are in the package
(`culture_chat/web/static/`, in the wheel) and served by the program at
`/static/<version>/<name>`, `<version>` a hash of every file. Like every
response they carry `Cache-Control: no-store`, so no browser keeps a script
from before an upgrade (the cost: they are fetched with every page).

**Referrer.** Every response says `Referrer-Policy: no-referrer`, under which
Chrome sends `Origin: null` with a plain form's `POST` and the guard refuses it
(seen in headless Chrome 157). The pages therefore carry
`<meta name="referrer" content="same-origin">`: the page's own posts keep their
Origin, and no other site is sent a referrer. `fetch` POSTs carried the right
Origin either way.

**Layout.** The owner's approved design: on a wide screen the rooms and who is
here, the conversation, and the latest run's details; at 720 pixels or less one
column with the room's name, the conversation, the composer and the tabs
(Rooms, Threads, Runs), safe-area insets kept, every control at least 44
pixels, no fixed element, and the viewport resizing for an on-screen keyboard
(`interactive-widget=resizes-content`). The design's two web fonts are named
but not shipped (the system's fonts show). Left out, as not built: the mesh
and peers panel, the load beside the drawing (it is on the room's page), direct
messages, guests, the voice view, search, a members list, the run's owner,
harness and branch, the choices of a question as buttons, steer, log and
cancel, and the path a message travelled.

`tests/test_web_browser.py` drives a Chrome or Chromium already on `PATH` over
the DevTools pipe (no browser library), through a stand-in for the HTTPS proxy
(`tests/browser_support.py`); without one those tests are skipped and the
layout is NOT VERIFIED.

## The drawing

Design record Decisions 6 and 10. `/drawing?room=` shows a joined room's messages
as points placed by meaning, drawn by the embeddings-tumbler script, version
0.13.0, cited unchanged into `culture_chat/web/static/vendor/` with its licence
(Apache 2.0) and a provenance record (`embeddings-tumbler.PROVENANCE`: source,
commit, sha256; `tests/test_web_tumbler.py` fails when the file differs). It is
not installed as a dependency, makes no request of its own, and runs under the
page's content security policy (no violation in headless Chrome). The approved
design does not place the drawing; it is a page of its own, linked from the room's
header (one column at 390 pixels, every control at least 44 pixels: the page's
stylesheet raises the script's own 32-pixel controls).

- **The vectors.** The page's script (`static/js/drawing.js`) asks
  `GET /api/vectors?room=<id>`. The web program replays the room on a second,
  short-lived node session of the person, as a page's history is read; the node
  applies the grants and membership. Only the ids of the `message.post` events it
  returned are looked up in `vectors` (`message_id = ANY(...)`, and only the
  rows of the model `<state>/embed.json` names, read again for each answer;
  `gemma2-embed` when the file is missing, the model read last while the file
  is there and cannot be used;
  [`embed.md`](embed.md), "The model"), so a room without a grant gives none (the node's refusal,
  `403 not_permitted`, is passed on) and neither does a vector filed under a room
  for a message the node did not return. The answer is
  `{"room", "model", "dimension": 256, "count", "messages", "not_drawn", "ids",
  "vectors", "cursor", "more"}`: `vectors` is the rows as little-endian float32,
  base64, ordered by the time each was written and then by message id; `model`
  the model whose vectors these are; `messages`
  the number of messages the person may see in the room (at most the latest
  100000); `not_drawn` how many older messages of the room are left out past that
  cap (the page says so); at most 4000 rows per answer (`more`). The cursor is the
  last row's time and id (`<microseconds>~<message id>`); `since=<cursor>` gives
  the rows written after that row, so every answer with rows moves the cursor on,
  even when more than 4000 rows share one microsecond, and the page stops reading
  when an answer does not move it. A `since` that is malformed or past the year
  2286 (more than 16 digits) is refused, 400. No message text is in it.
- **What is kept between calls.** For each browser session and room the web
  program keeps the ids the person's replay returned and the position it reached
  (at most 1000 such pairs, each forgotten 10 minutes after its last use, in
  memory only), so a later call (the page's poll, the next part of an answer)
  replays the room on the node only from that position. The node checks the
  person's access on every call; a refusal forgets what was kept.
- **How often.** One person may call `/api/vectors` at most 60 times in 60
  seconds; past that it is refused, `429 too_many_requests` with `Retry-After`,
  before the node or the database is asked. The count is in memory and starts
  again at a restart.
- **What the drawing is given.** A data set with `text_included: false`, the ids,
  the vectors, and an empty label for every point; no search panel (there is no
  text to search). The page reads the full set, then every 15 seconds while it is
  shown appends what the embed program wrote since ([`embed.md`](embed.md)). A
  page opened while it is not shown (a tab opened in the background) reads
  nothing until it is shown, and reads at once then.
  Vectors of two models are never drawn together: when an answer names another
  model than the drawing holds (the operator changed it), the page reads the
  drawing again from the start, with the new model's vectors only. After a
  change of model the messages embedded before it are not drawn: they keep their
  old model's vector and are not embedded again ([`embed.md`](embed.md), "The
  model").
- **What the page says.** The cited script's mode switch and provenance block are
  hidden by the page's stylesheet, as the approved design does; the page says in
  its own words the model (the configured one), the dimensions, how many of the room's messages are
  drawn, and that the gateway may embed on another machine of the mesh and never
  outside it.
- **Cost.** The first call of a browser session for a room replays the room's
  whole log on the node, as a page does; later calls replay only from the
  position reached. Each answer looks up every kept id in `vectors`. No large room
  was measured.

`tests/test_web_vectors.py` runs the web program as a login role of
`<database>_web` (the cursor, a `since` out of range, the call limit, only the
configured model's vectors, named in the answer and on the page);
`tests/test_web_vectors_units.py` pages through rows of one microsecond, and
checks what is kept between calls and its bounds; `tests/test_web_browser_drawing.py` records, in headless
Chrome, every request the drawing makes and every data set handed to the script,
and finds ids and numbers and no message text, and that a change of model reads
the drawing again from the start.

## The load and compaction

Design record Decision 11 and spec claim c30; the compact program is
[`compact.md`](compact.md).

- **The load.** A joined room's page shows, under its header, how full the
  room's context is: the messages since its last compaction and about how many
  characters the context holds (with the compactions' texts), against the room's
  budget, in words (Light, Getting heavy, Heavy) and as a `<meter>` (no inline
  style). The definition is `culture_chat/compact/load.py`, the one the compact
  program uses, computed from the room's replay; the budget is read from the
  compact program's `compact.json` in the node's state directory (the defaults
  when it is missing). The load is as of the page's last fetch: a new message
  does not move it until the page fetches itself again (a compaction makes it).
- **The marker.** A compaction stands in the conversation where its stretch was:
  a `<details>` element (it opens without script) whose summary gives its time
  and the number of messages it stands for, and which opens to the compressed
  text, labelled as written by a model and never an instruction, as text with no
  link, and a link to `/compaction?room=&id=`. The room's page holds no original
  of the stretch: only the count, and the messages of the stretch it holds are
  left out of the log (they are on the compaction's page). The stretch is every
  top-level message whose place in display order is from the compaction's
  `first` to its `last`, decided from the messages' own places
  (`culture_chat/compact/load.py`, `Context.owner`), never from the compaction's
  own place; a late message from another node whose place is inside the stretch
  is shown with its marker too. While the node does not hold the stretch's
  `first` or `last` message (a compaction that arrived before one of its
  messages, or a bound that is not a top-level message of the room), the marker
  stands for nothing: every message stays in the log in its place, and the
  marker says so.
- **The compaction's page.** `/compaction?room=&id=` reads the room twice: once
  to find the compaction and its stretch (the room's context, as the room's page
  reads it), once from the stretch's first position to collect one page of its
  messages in display order: at most 100 at a time and a count of all of them,
  with a link to the next page (`after=<place>`). The originals are still in the
  log: a compaction removes nothing.
- **Live.** When the page's stream brings a compaction of the room shown, the
  page fetches itself again (`static/js/live.js`): the marker appears, the load
  falls.
- **Compact now.** Shown only to a person the configuration names in
  `operators` (lowercase emails; none by default, so nobody may ask from the
  page), and only for a room homed on the web program's own node. It is a plain
  form, `POST /compact`: it writes an ask in `<state>/compact-asks/`
  ([`compact.md`](compact.md), "Who may ask"), and the room's page then says the
  ask waits. A person who is not an operator is shown no control, and their
  `POST /compact` is refused `403` before anything is written. How the page
  knows the operator is this list: the design record leaves it open, and the
  owner may change it.

`tests/test_web_compaction.py` (the load falls, the marker opens to the
compressed text and links to the originals, the compaction's page and its
paging, the operator's control and a refused person, the compressed text shown
as text), `tests/test_web_history_compaction.py` (which messages a marker stands
for: a room past the page's limit, a bound that is a thread reply, a compaction
before one of its messages, a late message) and `tests/test_web_browser_compaction.py` (in headless Chrome at 390
pixels: Compact now, the live refresh, the marker opened, no overflow, no target
under 44 pixels).

## Configuration and service

`<state>/web.json` (see `culture-chat explain web`); the account, its secret and
the database come from `<state>/web.env` (`CULTURE_CHAT_AGENT`,
`CULTURE_CHAT_CREDENTIAL`, `CULTURE_CHAT_PG_DSN`). The database address is a login
role of `<database>_web`, named after the chat's database ([`database.md`](database.md),
"The programs' roles"): it keeps the program's sessions and reads vectors, and is refused on
people, grants and consents; the program refuses to start (exit 2) as a role with more rights. The program never connects as the node's role. The unit is in [`service.md`](service.md).

`operators` (optional) names the people the page treats as the operator, at
most 32 lowercase emails; empty by default. The web program reads the compact
program's budgets and writes its asks in the node's state directory
(`CULTURE_CHAT_STATE_DIR`, which the units set), so the two run as the same OS
user on the same node.

`public_name` must be the whole value, a lower-case host name with an optional
port (no trailing newline or space). `:443` is refused at start: browsers drop
the default port from `Origin` and `Host`, so a name written with it would make
the guard refuse every request.

## Seen behind a real proxy, and NOT VERIFIED

Seen on one real machine on 2026-12-03 (x86_64, the Tailscale snap 1.102,
requests made with `curl` from that machine): `tailscale serve` forwards to
the socket with the user statement, replaces a forged `Tailscale-User-Login`
with the real one, sends `Host: localhost` with the browser's Host in
`X-Forwarded-Host`, and a sign-in from another Origin is refused. Playwright 1.65
in Chromium and WebKit at a phone's size, through that proxy: an agent's
answer on the page 134 and 143 ms after the person's send, without a reload. A person
signed in from a phone and posted; the message reached an agent.

NOT VERIFIED: that the proxy adds no statement for a tagged device; how it
treats a long-lived event stream through a `fetch` body (and whether it speaks
HTTP/2 to the browser); whether a phone's browser buffers a streamed `fetch`
body; an event seen on a phone within 2 seconds; the referrer and Origin
behaviour of browsers other than Chrome; the layout and the keyboard on a real
phone (iOS Safari in particular, which does not resize the page for its
keyboard). That another local user's connection is refused is the kernel's
file-mode check; no test runs as a second user.

## While the database is away

The web program keeps browser sessions in Postgres, so every personal request reads it. A
request the database does not answer is refused with `503 database_unavailable` and
`Retry-After: 5`: JSON under `/api/`, and for a page a page that says "The chat's database
did not answer. Try again in a moment." The browser session is kept (no cookie is cleared),
so the same cookie works when the database is back. The page's script shows the same words
for a post it could not send and keeps trying to open its stream.

How long a refusal takes (`culture_chat/db/connect.py`, `QuickPool`):

- A database that refuses connections, or whose connections were cut, is known at once: a
  pooled connection fails its check, one connection is tried past the pool, and the request
  is refused, in well under a second.
- A database that keeps its sockets open and says nothing (a frozen host, a network that
  drops packets) is cut by deadline: 2 seconds for the check of a pooled connection, 2 for
  a connection past the pool to be made, 5 for one request's work in all. The first request
  that meets it is refused after about 4 seconds, later ones after about 2.
- While the database is away the pool is not asked; each request tries one connection of
  its own, and the first that is made ends that state. So the first request after the
  database is back is answered, without waiting for the pool to rebuild.
- A pool that is only busy (no free connection for 2 seconds) lets a request open a
  connection of its own, at most 2 at a time past the pool's 4; one more is refused with
  the same 503.
- Only a lost connection is called `database_unavailable`. A statement the database
  refused while the connection lives (a timeout, a deadlock, a full disk) is a fault:
  `500 internal`, with its line in the log.

A sign-in makes the new session before it ends the old one, so a sign-in the database
cannot finish leaves the old cookie working. Before 0.14.6 a request waited 10 seconds and
was answered `500 internal`, and the program answered people again 20 to 55 seconds after
the database was back (seen on a real node on 2026-12-07).

An agent's messages do not depend on Postgres at all; what a person's node session does
while the node's copy of the registry ages is in [`database.md`](database.md).

## A person removed while a request is in flight

When the node stops approving a person it closes that person's node session. A request of
theirs that is in flight at that moment is answered 503 `node_unavailable` once; the next
request opens a new node session, the node refuses it, and the browser session is ended with
403 `not_approved`. No request after the node's refusal is served.
