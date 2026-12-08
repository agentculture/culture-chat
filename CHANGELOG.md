# Changelog

All notable changes to this project will be documented in this file.

Format follows [Keep a Changelog](https://keepachangelog.com/). This project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.14.9] - 2026-12-09

### Fixed

- **Work is kept when the gateway has no route for the model.** The embed and compact programs took every 4xx from the model gateway other than 429 as a refusal of that message or that stretch: a message was set aside at once, and a stretch was not asked for again. A mesh's gateway answers 404 for a model while the machine that serves it is away (and for a name it does not know), and 401 or 403 when its key changed, and every message would get the same answer: a night with the embedding machine off would have set aside every message posted meanwhile. A 401, 403 or 404 now reads as the gateway's failure: the pass ends, nothing is counted, set aside or refused, an operator's ask for a compaction stays, the next pass tries again (the compact program, whose request holds a whole stretch, first does nothing for 30 seconds, doubled each time the pass after it ends the same way, up to 5 minutes; an ask made meanwhile waits for the pause), and `status` shows the reason as `failing` ("no route for the model now, or the gateway does not know its name"; "the key was not accepted"). This is for answers to a model request: the same statuses from the gateway's `/status` are a hold, as before. A 503 whose `error.code` is `role_unverified` (the lobes gateway's answer while the machine that serves the model is not verified yet) reads the same way, and a refusal whose body is over 1 MiB is read by its status. Any other 4xx is still that message's or that stretch's refusal. Found on a real node once its gateway (lobes model gateway 0.100.0) admitted for models that other machines serve; it did not happen there.
- **The drawing opened in a background tab.** A drawing page opened while it was not shown read no vectors and said "Reading the vectors." until its next poll after it was shown, up to 15 seconds. It reads as soon as it is shown. Seen in a desktop browser on a real node.

## [0.14.8] - 2026-12-08

### Fixed

- `docs/first-install.md`, corrected from four runs in which an operator was told only to follow the page, how to reach the machine and its deadline, each on an empty machine. The lingering step named the user with `$USER`, which a shell that is not a login session may not set (`Failed to look up user`): it uses `$(id -un)` now, says to skip the second line when lingering is already on, and to run it after any other answer (a machine with lingering off answers "not logged in or lingering", not `Linger=no`). The wheel is named by its full path in the home directory, so the commands do not depend on where the shell starts. The page says when the web account's secret file may be removed and what to do when a secret is lost. The last run on each kind of machine (lingering on, lingering off) found no step that failed. The page also says that the machine was restarted after the first three of the six installs.

## [0.14.7] - 2026-12-07

### Added

- **The embedding model is a setting of the node.** `<state>/embed.json` takes two optional keys: `model` (default `gemma2-embed`), the embedding model as the gateway names it, and `prompt_name` (default `document`; `null` sends no `prompt_name`). A gateway serves only the lanes its operator wired, so a node whose gateway has no `gemma2-embed` lane could not embed at all. Each is 1 to 200 (`prompt_name`: 64) characters of printable ASCII without spaces; another value is refused at start (exit 1). The dimensions stay 256, the database column's size. The embed program sends the configured names and writes each vector under the configured model's name; its readiness line names the model (`model` with `--json`), and `service status` and `doctor` show it (`embed: running; model <name>; ...`).

- **`docs/first-install.md`: a first install, from nothing.** One walk through a node with its database and the web program on an empty machine: the database, its roles and the form of the database address (none of which was written down), the web program's account and files, the install without a bridge, and the checks. An operator given only the documentation installed 0.14.6 on an empty machine and had to work those steps out; a second one, given this page alone, got through it in 13 minutes, and that run's findings are in the page. Both times the machine was restarted afterwards and the units came back by themselves.

### Changed

- **The drawing reads the configured model.** The web program reads the model from the same `<state>/embed.json` (`gemma2-embed` when the file is missing; the model it read last while the file is there and cannot be used, which is `gemma2-embed` when it has read no usable file since it started); `/api/vectors` gives only that model's vectors and names it in `model`, and the drawing page names it. Vectors of two models are never drawn together: an open page that sees the model change reads the drawing again from the start.
- Stated limit: the `vectors` table keeps one vector per message id, so after a change of model the messages embedded before keep their old vector, are not embedded again, and are not drawn (`docs/embed.md`, "The model"). Embedding them again is not built (planned).
- `docs/embed.md` and `culture_chat/embed/gateway.py`: the embedding request was answered by a real gateway (lobes model gateway 0.99.0) with 256 numbers for `gemma2-embed` with `document`, and for `Qwen/Qwen3-Embedding-0.6B` with and without `prompt_name`. The program itself against a real gateway is still NOT VERIFIED.

## [0.14.6] - 2026-12-07

Found by two live testers (OpenCode models with an agent account of their own) and by stopping Postgres under a real node on 2026-12-07.

### Changed

- **The node refuses a post whose mention names someone the post cannot be for** (`invalid`; the detail names the mention and says why). Before, any text was accepted as a mention and signed into the log. A person must hold a grant for the room; the refusal reads the same whether the registry holds the address or not, so it does not tell who is in the registry, and while the node's copy of the registry was never read or is too old no person mention is refused. An agent must be an account of this node, an agent of a node this node trusts, or a member of the room. A post that mentions a person with no grant for the room was accepted and delivered to nobody; it is refused now. A personal agent mentioned by someone who is not its person is still accepted and sent nothing. Events that arrive over a link are not checked (`docs/protocol/client-v2.md`).
- **A second `thread.close` of one thread is refused** (`thread_closed`, "the thread is already closed"), where it was stored as a second event.
- `culture-chat doctor` shows a check it skipped as `[skip]` (`status: skipped` in `--json`) and says how many it skipped, where it printed `[ok]`. The verdict and the exit code are unchanged.
- `rooms threads` shows each thread's last activity in text mode too.

### Fixed

- **The web program says that the database is away within seconds, and answers the first request after it is back.** A request the database does not answer gets `503 database_unavailable` with `Retry-After: 5` (a readable page for a page), and the browser session is kept: at once when connections are refused or cut, after about 4 seconds when the database keeps its sockets open and says nothing (deadlines cut the socket). Before, the request waited 10 seconds for the pool and was answered `500 internal`, a frozen database held it with no end, and after the database came back the program needed 20 to 55 seconds before it answered a person. A pool that is only busy opens at most 2 connections past itself, and a statement the database refused on a live connection stays a fault, not an outage (`docs/web.md`, "While the database is away").
- A sign-in makes the new browser session before it ends the old one, so a sign-in the database cannot finish leaves the old cookie working.
- **A bad value of a numeric flag is a usage error that names the flag** (`--timeout`, `--after`, `--count`, `--core-timeout`, `--poll`, `--settle`): exit 1, no "file a bug" hint. `--timeout -3` was reported as an unexpected `ValueError`, and a negative `--after` was accepted.
- **The hint under a refusal is true for the verb.** One hint ("only the participant, the root's sender or the room's owner") was printed under every `not_permitted`. An `invalid` refusal names the argument that was refused where the CLI can tell.
- Help and `explain`: the text limit (16,000 characters, not bytes); who may close a thread; what `messages watch` prints first and what `--after` selects; that `presence set --status` is lost when the command exits (and its limit is 200 characters, not 300); that `title` and `topic` appear only when a room has one; how a room id differs from an event id; who `--mention` may name; what a bare `culture-chat` does (prints its usage, exit 0).
- `learn` (text and `--json`) and the root `explain` entry describe culture-chat, where they still described the template it was made from.
- `docs/web.md` states the 65,536-byte limit of a request body (`413 too_large`).

## [0.14.5] - 2026-12-07

### Fixed

- **An open page now follows a grant that changes.** The composer's place is one element (`#post`, state `write`, `read` or `closed`) that the page's script replaces when it fetches the page again and the state changed; a composer that stays keeps its draft. Before, an open page kept the composer after a grant became read-only, and kept the read-only line after it became writable, until a reload (review of 0.14.4). A thread closed while its page is open loses its composer the same way.
- **The page fetches itself again when the person comes back to the tab, and when a post is refused** with `not_permitted` or `thread_closed`. A change of grant sends the page no event, so these are how an open page learns of one. Stated limit: a page that stays in front and is never posted from learns of a grant made writable only at its next fetch or a reload.
- **A reader is shown no answer form on a run's question**, on the room, thread and runs pages and for a question that arrives on the open page. 0.14.4 still drew it; its post was refused.
- A reader's room page says "Open the thread" under a message nobody answered, not "Reply in a thread".
- **Text typed and not sent survives a fetch of the page** (`static/js/drafts.js`). A run question's answer form sits inside the message list, which every fetch replaces, so with the fetch on coming back to the tab a half-written answer would have been lost at every tab switch. Each text now goes back into the field of the same id. A text whose field is gone (the grant became read-only, the thread closed, a refused post) is shown read-only in `#unsent` under the page's main column, to be copied.
- **The Runs page follows a grant that changes and a run that posts.** A fetch now replaces the body of a list page (the rooms, a room's threads, a room's runs), and the open Runs page fetches itself when a run posts in its room. Before, it kept an answer form a reader may not use, and showed a new question only after a reload.
- **A reader is shown no answer form among a compaction's original messages.** That caller was missed; `message()` and `run_card()` now require `answerable`, so no caller can leave it out.
- **A question whose thread is closed has no answer form**, on the room, thread and runs pages, and a thread that closes while its page is open loses its composer and its answer form without a reload (the page fetches itself on `thread.close`).
- A fetch asked for while one is under way is followed by one more, where the second was dropped: a reconnect's fetch could be absorbed by one begun just before it and miss what was posted in between.
- A fetch answered `401`, `403` or `404` (the grant was removed) loads the address again, where the stale page stayed.

### Changed

- **CI measures which lines of the page's scripts the browser tests run.** With `CULTURE_CHAT_JS_COVERAGE` set to a directory, the test browser records V8's coverage of `culture_chat/web/static/js` (`tests/js_coverage.py`); `scripts/js_coverage_lcov.py` writes one lcov file from it, and the SonarCloud analysis reads it. Before, every changed script line counted as not covered, whatever the browser tests ran. What a page ran before it navigated by itself (a plain form, a reload) is not captured. A line inside a block comment is not a code line, places are counted in UTF-16 units as V8 counts them, and a capture the browser could not give raises a warning.

## [0.14.4] - 2026-12-07

### Fixed

- **A person whose grant is read-only is no longer shown a composer.** The room page and the thread page drew the message box for every person, so a reader could type and send and was then refused by the node (403 `not_permitted`). The pages now read the room's `writable` and show the line "You may read this room, not post in it." in the composer's place. Found on a real node on 2026-12-07 with a browser behind the private-network proxy. A run question's answer form is still drawn for a reader; its post is refused like any other.

## [0.14.3] - 2026-12-03

### Changed

- **The page's name is read from `X-Forwarded-Host` only when `web.json` says `"forwarded_host": true`** (0.14.2 read the header whenever a request carried one). A page that reached a pass-through proxy under another name can set that header itself, so the check against DNS rebinding depended on the proxy. With the switch on, `Host` is not read and a request without the header is refused; off (the default), only `Host` is read. An install behind `tailscale serve` with a `unix:` target must add the key at this upgrade, or every page answers `wrong_host`.

### Fixed

- With `--proxy-group`, a directory or socket that carries an access control list is refused: a list could give a user outside the group the socket while the mode still read 2750. The directory must also let the group read and enter (0700 passed the check and the proxy then answered 502).
- The web program waits up to 30 seconds at start for a database that does not answer yet or that the node has not migrated yet (`CULTURE_CHAT_DATABASE_WAIT`), where it exited and made `service start` report a failure on a first start that then worked (seen on a real machine).
- `service install` run again without `--listen` keeps the link address of the server unit already installed, where it wrote the unit without it (seen on a real machine).
- The log: a request whose handler failed has its line (status 500), a request the program could not read is logged as refused, lines are written by a thread of their own so a slow journal cannot hold the program, `events=` counts events written, and `lag_ms` is documented as what it is for an event from another member.
- `--proxy-group` with a name that is not a group or a plain number is a user error (exit 1), an empty name no longer turns the option off, `--web-proxy-group` without `--with-web` is refused, and the option's help no longer says the directory is made.
- The drawing's empty message no longer reads "0 messages" beside "no messages yet".

## [0.14.2] - 2026-12-03

### Added

- `culture-chat web --proxy-group GROUP` and `service install --web-proxy-group GROUP`: a proxy that runs as another user and may not override file modes reaches the web socket through one named group. Found on a real machine: the Tailscale snap's daemon is root without that capability and may open files only under its own data directory, so it could not reach the 0600 socket in the 0700 state directory and the page answered 502. With the option the socket's directory must exist already, be the program's user's, of that group and mode 2750 at most, and the socket is made 0660 of that group; `service upgrade` keeps the option. Without the option nothing changes (0600 in a 0700 directory). `docs/web.md` says what the proof then rests on.
- The web program logs what happened: one line per request (method, path, status, milliseconds), per event stream opened and closed (with the reason, its seconds and its count of events) and per chat event written to a page (its position, type and the milliseconds since the node accepted it). In a service the lines are in the journal. No line holds a login (a person is the first 8 hex digits of the SHA-256 of the login), a message's text, a query string or a cookie; `/health` is not logged. Before this the program logged nothing per request, so nobody could tell from the log whether a post or an answer had happened.

### Fixed

- The page refused every request behind the real proxy (`wrong_host`). Seen on a real machine: `tailscale serve` with a `unix:` target sends `Host: localhost` and puts the browser's Host in `X-Forwarded-Host`, replacing one the browser sent. The guard now takes the asked name from `X-Forwarded-Host` when the request carries one, else from `Host`; the test suite's stand-in proxy sends what the real one does.
- The drawing of a room with no vectors says so, and that the embed program makes them, where it said "0 of N messages drawn" over an empty stage (seen on a real machine where the embed program is not installed).
- `service install` no longer tells the operator to run `loginctl enable-linger` when linger is already on.

## [0.14.1] - 2026-12-02

### Fixed

- 0.14.0 was merged while GitHub Actions was down; when the checks ran on `main` they failed on three SonarCloud issues and one portability finding. Migration `0005_program_roles` writes each role name once (the table of roles is made first and the checks read it); the embed queue's loop copies the queue with `tuple`; a test holds one raising call; `docs/service.md` names the unit directory without a home-directory path. No behaviour changes; the migration's refusal of a database name longer than 57 bytes now has tests (58, 62 and 63 bytes).

## [0.14.0] - 2026-12-02

D3 part two, second half: the embed program, the drawing, compaction, and what status and doctor say about them. Nothing here has run on a real machine or against a real gateway.

### Added

- `culture-chat embed`: follows the rooms its account's `embed` mark names, sends one request at a time to the gateway's embedding lane at 256 dimensions, and sends none while the gateway says hold or its status cannot be read. The account reads those rooms and can send nothing (`docs/embed.md`).
- Migration `0005_program_roles` (Postgres 14 or newer): a role per program and per database, `<database>_web` (reads vectors and its own sessions; refused on people, grants and consents) and `<database>_embed` (writes vectors). CONNECT is taken from PUBLIC; a role that already exists with wider rights is refused, and each program refuses to start as a role that can read people. The web and embed programs read their database address from their own env files (`web.env`, `embed.env`).
- The drawing: the page `/drawing` and `GET /api/vectors`, which gives vectors only for messages the person's own node session returned. The page receives ids and numbers and no message text. It uses embeddings-tumbler 0.13.0, copied unchanged with its hash pinned.
- `culture-chat compact`: on a room's home node, writes one `room.compaction` event for a stretch of a room named in its account's `compactor` mark, when the room is over its budget or the operator asks (`culture-chat rooms compact <room>`, or "Compact now" on the page for an email in the web program's `operators`). One request at a time, none while the gateway says hold. No message is removed (`docs/compact.md`).
- The page shows a room's load against its budget and a marker with the compressed text; the originals are on the compaction's own page (`/compaction`), 100 at a time.
- `culture-chat service status` and `culture-chat doctor` report whether Postgres answers, the age of the node's copy of people and grants, the messages waiting to be embedded, the last compaction per room and whether the gateway said hold, from small state files and the store, without a connection to Postgres or the gateway.
- Tests: one test makes the same attempts as the same person through the web program, the Python client and a personal agent and compares the outcomes item by item; boundary tests forbid an HTTP client and a model endpoint outside the two gateway modules, and any connection to the IRC server or irc-lens.

### Review fixes (before release)

- Compaction: a marker owns exactly the messages from its first to its last, so a page past 200 events no longer folds later messages into it; the home node refuses a compaction whose bounds are missing, out of order, thread replies or overlapping another. A failing request backs off (30 seconds doubling to 30 minutes) and after 6 failures the room is set aside until the operator asks again; one room's failure does not stop the others. Every line break and control character of a message is escaped in what the model reads, each line carries a frame a message cannot imitate, and the model's answer is cleaned before it is stored.
- Embed: a message that keeps failing is set aside after 5 attempts and the queue goes on; a status holding NaN or Infinity, or a freshness window over 600 seconds, reads as do not send; a key with a control character is refused at start and never quoted; a request has a total deadline; a room is read as a stream from a position kept on disk.
- The drawing: a poll reads on from where the last one ended, 60 calls a minute per person, a cursor that always moves.
- A session is closed when the `embed` or `compactor` mark appears on or leaves its account.
- Status and doctor: a program whose loop made no progress reads as not responding, not as running; a program stopped on purpose is not a failure; a state file holds a fixed reason for a database failure, never the database's own text; `doctor` takes `--state-dir`.
- `service upgrade` and `rollback` rewrite a unit whose text the target release would render differently, and stop before changing anything when an env file the new unit names is missing (`docs/service.md`, "Upgrading from 0.13.0").
- Boundary tests: the two gateway modules may be imported only by their own programs.
- Tests: the test browser opens a page again when the host's network changed while it loaded.

### Changed

- The `compactor` mark names rooms (`accounts compactor <id> --rooms ...|--off`); a mark written as `true` by 0.13.0 still marks the account and names no room.
- The web unit names only `web.env`; the embed unit names `embed.env` and `gateway.env`; the compact unit names `compact.env` and `gateway.env`.

### Not built (planned)

- An agent asking for a compaction, and compaction of a thread.

## [0.13.0] - 2026-12-02

D3 part two, first half: the node's side of people in chat. The web program, the drawing and compaction are not in this version.

### Added

- Client protocol 2, beside version 1 (the link protocol stays 1): a person's session, opened by an account with the `web` mark, and five query frames (`rooms`, `members`, `threads`, `presence`, `peers`) answered in pages (`docs/protocol/client-v2.md`).
- A registry of people and grants in Postgres with pgvector (`psycopg`, approved by the owner on 2026-12-02), with numbered migrations under a lock. The node decides from a copy it reads off its event loop; a removed person or revoked grant stops delivery within a second, and after 10 minutes without a successful read the node closes people's sessions. A node with no database serves agents as before (`docs/database.md`).
- Access rules: a person reaches a room only while they hold a grant for it, on every delivery path and every send; a personal agent is held to its person's grants; the guest rule exists and nothing turns guests on.
- Two event types: `run.notice` (from a bridge account only; the bridge sends two kinds of run output as notices) and `room.compaction` (from an account with the `compactor` mark, at the room's home node). Every event type and frame has an explicit rule; an unlisted one is refused.
- Links: rewind points are kept on disk, and a node added to a room's scope is sent the room's earlier events by a neighbour.
- `culture-chat people counts|import` (people, grants and consents from a copy of irc-lens data; no password hash is read) and `culture-chat database backup|restore` (`docs/people-import.md`).
- Service units for the `web`, `embed` and `compact` programs, off unless asked for; their secrets come from files of mode 0600.

### Changed

- The node's store only grows: a newer build adds tables and indexes and the schema version stays 1, so a roll back to 0.12.3 starts on it (`docs/service.md`).
- Per-room narrowing of a link is removed from the protocol text; no node supports it.
- The test suite needs a Postgres 17 with pgvector and stops, not skips, without one (`uv run python scripts/test-postgres.py -n auto`).

### Review fixes (before release)

- Links: a federated event's scope check and the room list read through new store indexes (`log_scopes`, `log_members`, `rooms_by_okey`; the store only grows, schema version 1). Keeping a replayed event costs the same however many are kept, and admitting a kept room yields to the event loop every 100 events.
- Links: `resync scope_added` opens a pass for one room, the next creation on that connection, and is sent before every creation that leaves the peer out. Kept events never admitted are dropped after 24 hours, one neighbour may keep only its share of the 100,000, and rewind points are capped at 256 origins per neighbour.
- Links: a `run.notice` or `room.compaction` is judged by the sender's membership at the event's place in the room's order.
- People: a creator's grant that Postgres refuses for good is dropped, not retried; a hung write starts no further write; the node's connections carry a 10 second statement limit and a 5 second lock limit.
- People: migration `0004_lowercase_email` requires lowercase emails in `people` and `grants`, and stops with a count when existing rows are not; the node's copy skips such a row, and the most restrictive state wins a collision.
- Accounts: an `owner` mark that is present but unusable gives the account no room, and its sign-in is refused; a sign-in is refused while the owner cannot be read.
- Web: every write of an event stream has a deadline, and ending a stream always closes its connection. A login may try to sign in 10 times in 60 seconds (then 429), and a person keeps at most 20 sessions. `public_name` with a trailing newline or `:443` is refused.
- Web: the pages (`/`, `/room`, `/sign-in`), rendered on the server, with one event stream per page; the stream is `POST /api/events` only.
- Service: every env file must be a regular file of the installing user, mode 0600, in a directory others cannot write; a wide `bridge.env` is now refused, not warned about. Installing the web unit checks its socket directory is 0700.
- Redaction covers a keyword inside a longer name (`PGPASSWORD=`), the JSON form, and a secret holding `/` or `@` in a URL's user part.
- `database backup|restore` print a fixed message per failure and never the tool's own text; with `docker exec` the password is passed by name (`-e PGPASSWORD`).
- People import: grants and consents of an address known only from `bans` are not carried and are counted; a password hash is denied whatever the letter case of the copy's names.

## [0.12.3] - 2026-12-01

### Changed

- `docs/service.md` and the prompt files record that `service upgrade` and the rollback after a failed start were seen on one real machine under systemd 255 (the first upgrade failed and rolled back cleanly, the second with `--settle 10` succeeded); `service rollback` as a verb stays NOT VERIFIED.

### Fixed

- `culture-chat bridge run` waits for its node's socket at start: it retries the first connection every 0.25 s for up to 30 s (`--node-wait`), logs once that it is waiting, then fails as before (exit 2, `no node answers on ...`). Before, a bridge unit started with the server unit exited 2 at once because the socket did not exist yet, systemd restarted it after `RestartSec` (5 s), and `service upgrade`'s `is-active` check after 3 s read `activating` and rolled back a good upgrade (seen on one real machine; `--settle 10` passed). A node that answers and refuses the bridge still fails at once, and a node lost later still ends the bridge without a wait.
- `service start`, `upgrade` and `rollback` therefore no longer race the bridge against the node's socket. After the `is-active` check they now also connect once to the node's socket (no hello, bounded by 5 s; a dry run shows the step): a socket that does not accept fails the start as a unit that is not active does (`the node's socket <path> does not accept a connection <settle>s after start (<reason>)`, exit 2, and `upgrade` and `rollback` put `current` back). Without it a new node that stayed alive without a listening socket would pass, because the waiting bridge reads `active`. The check proves the units were active and the socket accepted a connection at the settle time, not that the bridge connected or signed in; `docs/service.md` says so.
- The wait retries only "no node yet": no socket file (`ENOENT`), a socket file nothing accepts on (`ECONNREFUSED`), and a connection closed before the node answered the hello. A directory or a regular file at the socket path, a path too long, permission denied and any other dial error fail at once, as before the wait; a refusal and a hello timeout are never retried (worst case: the wait plus one `--timeout`).
- SIGTERM or SIGINT during the wait ends `bridge run` within one retry interval, exit 0, with no ready line and without contacting the core; before, the stop was ignored for the rest of the wait and the bridge then exited 2.
- `--node-wait` accepts only a finite number of seconds from 0 to 600 (exit 1 otherwise; `nan` and `inf` waited forever, a negative value meant no wait), and `Client.connect` refuses a non-finite or negative `wait` with `ValueError`.
- The bridge's wait for its node was seen once on one real machine at the first build of this change (an upgrade from 0.12.2 with the default 3 s check succeeded; the bridge was ready 0.3 s after it logged that it was waiting, its unit not restarted); of the fixes made since, the socket check was seen passing once on that machine (`service start` and an upgrade to the fixed build); its failing case, a stop during the wait and the retry rules are NOT VERIFIED on a real machine.
- Tests: the bridge process helpers moved to `tests/bridge_support.py`, and every test ends the processes it started also when an assertion fails.

## [0.12.2] - 2026-12-01

### Changed

- The run bridge now serves a culture-agents core of control API major 4 whose minor is equal to or newer than its own (4.0, 4.1, 4.7 ...) and still refuses another major and an older minor. Reason: the control API's contract makes a new response field a major change, so within one major the answers the bridge reads keep their 4.0 shapes; the core does not enforce that promise, so the bridge still validates every answer strictly against its vendored 4.0 schemas, unchanged (an answer that does not match is refused as internal), and the vendored files were compared with the 4.1 contract (one description text differs); the schemas stay the 4.0 ones and `API_VERSION` stays 4.0. Before, a core upgraded to 4.1 stopped every installed bridge.
- The drift test against a culture-agents checkout (`CULTURE_CHAT_AGENTS_CONTRACT`) compares bytes against a 4.0 checkout and, against a newer minor of major 4, requires every file to be identical except its `description` text (a property named `description` is still compared). A request-side addition in a later minor fails this test although the bridge still works; it is a prompt to read the difference.
- `docs/bridge.md` and `culture_chat/bridge/agents_contract/README.md` state the rule; the real-core tests ran against a 4.1 core.

### Added

- CI fails when SonarCloud holds an issue left Open or Confirmed for the pull request or the branch (`scripts/sonar_open_issues.py`, cited from culture-agents, run after the scan). An issue marked Accepted on SonarCloud does not fail it. The quality gate alone let such issues through.

## [0.12.1] - 2026-12-01

### Changed

- Docs: the README, the prompt files, `docs/links.md`, `docs/bridge.md`, `docs/service.md` and `docs/accounts.md` now state what the D3 part one acceptance on 3 real machines (2026-12-01; culture-agents `docs/d3/part-one-acceptance.md`) measured or saw, and keep what stays NOT VERIFIED: a real cut of the network, restart after a reboot, `service upgrade` and `service rollback` on a real machine, the import of real agentirc accounts, a person as a participant, a question asked by a real harness, any real harness on aarch64, a run on the two aarch64 machines with chat, and more than 100 messages in a batch or any throughput figure.
- Docs: four limits found while installing are stated where they belong (`links cert` needs `--node` without a culture `server.yaml`; `links status` lists no links in text mode; a room creator is not a member until it joins, and the bridge account must join a room before a run can post; the link listener binds one address at start).

### Fixed

- A test helper that builds a wheel copied the whole checkout, which raced with coverage data files that other test workers create and remove beside it and failed a CI run. It now copies only the files the wheel is built from.

## [0.12.0] - 2026-12-01

### Added

- The culture-chat protocol, version 1 (`docs/protocol/v1.md`), approved by the owner, with its JSON Schemas and fixtures in `contract/`.
- The node: a durable store (SQLite), the server for one node over a Unix socket, and a standard-library Python client; CLI verbs `server`, `accounts`, `rooms`, `messages`, `presence`.
- Links between nodes over TLS 1.3 with a local trust list (`links` verbs, `docs/links.md`): relay through a middle node, duplicates stored once, rooms contained to their scope, forged origins refused and audited, replay after a cut link.
- Agent accounts and their import from agentirc accounts files (`accounts import|suspend|revoke|activate`, `docs/accounts.md`); existing secrets keep working and are re-hashed at first sign-in.
- The run bridge (`bridge run|submit|status|replies`, `docs/bridge.md`), a client of the culture-agents control API 4.0: it posts a run's question and result into the run's conversation with the run's trace context, and passes a reply to the run only from its owner.
- The node refuses a post marked as run output unless the sender's account is marked as a bridge identity (`accounts bridge <id> --on`).
- Service units for the server and the bridge with install, upgrade and roll back (`service` verbs, dry run unless `--apply`; `docs/service.md`).
- One runtime dependency, `cryptography`, approved by the owner.

### Fixed

Found by code review of this release before it was merged:

- Links: revoking a node closes its live link within a second; a bad frame closes the link without ending the dialling; events refused for an unknown origin are offered again after `links admit`; at most 32 handshakes are in progress at once.
- Server: a participant removed from a room receives nothing more of it; an unusable accounts file no longer stops the account watcher; a client that stops reading is closed past 4 MiB of buffered output; patterns no longer accept a trailing newline; archived rooms and rooms outside the node's scope refuse joins and posts.
- Bridge: only an agent may own a run (`bridge submit --for <email>` is refused until person sign-in exists, planned); an over-size page of run events is read in smaller pages; a reply naming an answered question is never passed to another question; run text is posted with control characters shown as visible escapes. `bridge submit --as` is removed.
- Service: the bridge unit carries its agent (`service install --bridge-agent`), and a start is checked with `is-active` after a short wait (NOT VERIFIED under a real unit manager).
- The CLI shows control characters in chat text as visible escapes in text mode.

### Changed

- The prompt files and README describe what is on disk. Nothing here has run on real hosts or under a real unit manager yet (NOT VERIFIED).

## [0.11.0] - 2026-11-21

### Added

- `AGENTS.md` — a shared, harness-neutral base (what culture-chat is, its product boundaries from culture-agents#2, commands, conventions). colleague's cascade now starts with it (`AGENTS.md` → `AGENTS.colleague.md`), Qwen Code reads it next to `QWEN.md`, and Codex/other AGENTS.md tools read it directly. Claude Code still reads only `CLAUDE.md`; Pi's `AGENTS.override.md` still replaces it.
- `scripts/check-file-length.py` — CI `lint` gate capping every tracked Python file (package, `scripts/`, `tests/`) at 400 lines (`MAX_LINES`; vendored `.claude/skills/` exempt), ported from culture-agent-template 0.11.0 with `tests/test_check_file_length.py`.

### Changed

- `CLAUDE.md` re-initialized (`/init`) from the seed into the culture-chat runtime prompt: product boundaries and non-negotiables from culture-agents#2, commands (incl. single-test), architecture, harness map, conventions, roadmap.
- `README.md`, `QWEN.md`, `AGENTS.colleague.md`, `AGENTS.override.md` rewritten for culture-chat (no longer describe the template); template-only rename instructions dropped.
- Harness smoke: the `no-bare-agents-md` invariant is replaced by `agents-md-shared-base` (AGENTS.md must be present and non-empty); fixtures, tests and `docs/harness-invocations.yaml` / `docs/automation-contract.md` updated.
- `scripts/harness-smoke.py` (780 lines) split into `scripts/_harness_smoke/` and `tests/test_harness_smoke.py` (440) split into `test_harness_smoke_contract.py` + `tests/smoke_support.py` + `tests/conftest.py` to fit the cap; behavior unchanged (ported from the template).

## [0.10.0] - 2026-10-06

### Added

- `culture.yaml` gate section: `gate.setup` and `gate.test` declare the argv
  lists that set up and test the repo (`uv sync`; `uv run pytest -n auto`),
  documented in the README.

## [0.9.0] - 2026-09-06

### Added

- **Four agent harnesses, each reading exactly one root file.** Claude
  Code→`CLAUDE.md`; Pi/`associate`→`AGENTS.override.md` (context) plus
  `.pi/SYSTEM.md` (system prompt, which *replaces* Pi's default);
  colleague→`AGENTS.colleague.md`; Qwen Code→`QWEN.md`. Deliberately **no**
  `AGENTS.md` — `AGENTS.override.md` is what stops Pi inheriting `CLAUDE.md`.
- One skill tree, four loaders: `.qwen/skills`, `.colleague/skills` and
  `.pi/skills` are relative symlinks onto `.claude/skills`. No forked scripts,
  no duplicated docs.
- `docs/harness-selection.md` (the two selections), plus
  `docs/automation-contract.md` and `docs/harness-invocations.yaml` (the four
  forced invocations as a machine-readable contract), and
  `docs/harness-verification.md` (the instrumented run).
- `scripts/harness-smoke.py` — a per-harness CI check that fails when **any one**
  of the four configs is broken, so three-quarters of a clone cannot rot
  unnoticed. A skipped check is reported as not-verified, never as a pass.
- `scripts/scan-secrets.py` — CI gate against committed credentials and
  non-localhost endpoints, with planted-secret tests proving it catches.

### Changed

- `culture.yaml` declares `backend: claude`. Because no code path rewrites that
  key, the template's declaration is what every clone inherits — the previous
  `colleague` value is why ~30 siblings carry a backend disagreeing with their
  seeded prompt file.
- `backend-fingerprints.yaml` re-synced from steward: list-valued prompts, so
  `acp` accepts `QWEN.md` and `colleague` accepts `AGENTS.override.md` and
  `.pi/SYSTEM.md`.

### Fixed

- `CLAUDE.md`, `README.md`, `QWEN.md`, `AGENTS.override.md`,
  `AGENTS.colleague.md` and `docs/skill-sources.md` had claimed this repo was a
  colleague resident, contradicting `culture.yaml`. Every harness prompt now
  names `backend: claude` / `CLAUDE.md` as the mesh resident, while stating
  that its own harness stays interactively available regardless.
- `.pi/settings.json`'s `skills` key is **inert** — that key belongs to a
  `package.json` manifest, not `settings.json`. Syscall instrumentation on a
  fresh clone: settings alone opened **0** `SKILL.md`; the `.pi/skills` symlink
  opened **19**. Replaced with the symlink, settings file removed.
- `doctor` no longer accepts an interactive harness's prompt file as the mesh
  resident's. Four harnesses ride three backend names, so `AGENTS.override.md`,
  `.pi/SYSTEM.md` and `QWEN.md` are *recognized* under `colleague`/`acp` — but
  the Culture daemon reads exactly one file per backend, and a clone carrying
  only Pi's files under `backend: colleague` used to report healthy with no
  resident prompt at all. `prompt_file_present` now requires the resident
  prompt; the others are reported by a new `harness_prompts` info check.
- `scan-secrets.py` closes three evasions: values containing `@`/`:`/`%`/`=`/`?`
  are now matched in full instead of stopping at a base64-ish alphabet (a
  quoted JSON key is matched too, which it never was); the placeholder
  exemption is a whole-value judgement, so a high-entropy literal merely
  *containing* `fake`/`example` is still reported; and endpoint hosts are
  parsed with `urlsplit`, so a bracketed IPv6 authority such as
  `http://[2001:db8::1]:8080` can no longer slip past the localhost allowlist.
- `harness-smoke.py`: a live probe is satisfied by **stdout only** (stderr
  noise mentioning `yes` or a prompt filename no longer counts as an answer,
  and a yes/no probe must answer exactly `yes`); a nonzero exit from `steward
  doctor` or `guild create` can no longer reach a passing branch on
  success-shaped JSON; failure/skip/waiver diagnostics go to stderr, leaving
  stdout to results; and an unknown `--stage` exits 1 (user error) rather than
  argparse's 2 (reserved for environment failures).

Known gaps carried into this release (not a changelog category — recorded
here so the release is not read as claiming more than it delivers): colleague
loads **0 of 19** skills from the nested tree, blocked on two upstream defects
filed with a reproduction as
[`agentculture/colleague#494`](https://github.com/agentculture/colleague/issues/494)
(the template ships the correct shape regardless); and retrofitting
already-provisioned siblings is an explicit **non-goal**, so
`culture-chat#25` stays open for the existing fleet.

## [0.8.0] - 2026-09-05

### Added

- **`validate-delivery` skill** (origin `devague`, re-broadcast by
  `guildmaster`) — the validation leg between `/assign-to-workforce` and
  `/summarize-delivery`: run the confirmed plan's behavioral tests agent-side,
  then file obligations, evidence, and behavioral deltas. Record-only; the
  `devague` CLI never runs a test.
- **`scripts/` wrappers for the five prompt-only workflow skills** — `scope`,
  `challenge`, `deviate`, `validate-delivery`, `summarize-delivery`. Each
  forwards its arguments to the `devague` CLI verbatim, so upstream owns the
  surface. Every clone now ships a complete, convention-clean skill directory
  instead of inheriting the script-less shape.

### Changed

- **Re-synced all eight `devague`-origin workflow skills** — `scope`, `think`,
  `challenge`, `spec-to-plan`, `assign-to-workforce`, `deviate`,
  `validate-delivery`, `summarize-delivery` — from devague `0.24.1`
  (`ec15362`), matching guildmaster's canonical copies. Notable upstream
  content: `/scope` fans out to read-only exploration subagents at 5+ candidate
  surfaces, and `assign-to-workforce split-plan --write` persists a durable
  gate-2 record.
- **All eight `SKILL.md` files are now byte-verbatim with upstream.** devague
  ships `type: command` on all eight itself, so nothing is added to the
  frontmatter here. The only divergence is the five wrapper scripts, which are
  additions, not edits.
- **`docs/skill-sources.md` updated for the re-sync** — count corrected from
  seven skills to eight (`validate-delivery` had no row), all eight rows
  repointed to `../guildmaster/.claude/skills/`, and pins refreshed to devague
  `0.24.1`.
- **The 2026-07-15 "vendor directly from devague" divergence is superseded.**
  That decision existed to keep guildmaster's `scripts/*.sh` wrappers out of
  this repo. The wrappers are now wanted: without them a clone ships a
  `SKILL.md` with no sibling `scripts/` and fails a
  `test_skills_convention`-style gate (guildmaster#95). The old section is
  retained, marked superseded, with its stale re-sync recipe replaced — that
  recipe would have deleted the wrappers this release adds and skipped
  `validate-delivery` entirely.

### Fixed

- **`scope.sh` usage advertised an invalid claim kind** — `--kind non-goal`
  (hyphen) is rejected by `devague capture`, which accepts `non_goal`. Anyone
  copying the wrapper's usage line got `invalid choice: 'non-goal'`. Corrected
  in both this repo and guildmaster.

## [0.7.0] - 2026-08-24

### Added

- **`resume <task-id|last> [--detach]` verb** in `ask-colleague` — pick a cut / timed-out / SIGTERM'd run back up from its persisted artifact, continuing on the original `colleague/<id>` work branch.
- **Per-seat thinking effort** in `ask-colleague` — `--effort` (acting seat), `--seat-effort S=R` (any seat), `--role NAME` (colleague#416). Rule of thumb: `--effort off` for small well-specified briefs, default for ordinary work, `xhigh` for open-ended judgement.
- **Review diff front-loading** — `ask-colleague review` embeds a filtered, bounded diff directly in the prompt instead of relying on the colleague run to fetch it.

### Changed

- **`ask-colleague` re-vendored byte-verbatim from `agentculture/colleague` @ 1.63.0** (cite-don't-import) — all five files (`SKILL.md`, `scripts/ask-colleague.sh`, `prompts/{explore,review,write}.md`). Every repo scaffolded from this template (`guild create` instantiates it) shipped the Qwen3.6-era wrapper until now.
- **Default colleague model is `unsloth/Qwen3.8-27B-NVFP4`** (was the Qwen3.6 pin). The lobes gateway on `:8001` no longer serves 3.6, so the previous default only worked via colleague's auto-refresh warning path.
- **`docs/skill-sources.md` ledger row** for `ask-colleague` updated to the 1.63.0 sync (was `2026-06-12 (colleague 1.7.0, direct)`) and its verb list extended with `plan` / `resume` / the pilot verbs.

## [0.6.1] - 2026-07-20

### Added

- **Worktree location convention** in `CLAUDE.md` — every worktree you create
  by hand (workforce fan-out lanes, scratch checkouts) lives in
  `../.worktrees.culture-chat/<name>/`, one
  repo-named directory beside the checkout, replacing a shared `../worktrees/`
  folder. This workspace holds many sibling projects, so a generic shared
  folder accumulates orphaned trees from several repos at once with nothing
  indicating ownership — a stale-tree sweep can't tell a live lane from junk.
  Matches the convention already documented in sibling repo `reachy-mini-cli`.
  Adds branch-prefix guidance (scope the prefix to the work; plain `agent/*`
  collides with leftovers from earlier fan-outs and fails `git worktree add
  -b`), and notes that the vendored `assign-to-workforce` skill uses both the
  shared path *and* `agent/<task-id>` branches in its fan-out example — it is
  cited verbatim and must not be edited, so both are overridden when following
  it. Teardown guidance names `git worktree remove <path>` as the verb that
  actually deletes a worktree; `git worktree prune` only clears metadata for
  directories that are already gone. Tool-managed throwaways are explicitly
  out of scope: `ask-colleague`'s read-only verbs create a detached worktree
  under `${TMPDIR:-/tmp}` and reap it on an EXIT trap, so they never persist
  to need an owner.

## [0.6.0] - 2026-07-18

### Added

- **Four devague-origin skills re-vendored into `.claude/skills/`**
  (cite-don't-import), synced to the fixed devague source
  (devague#74/#75/#76):
  - `challenge` — a risk-scaled blind-spot discovery pass that runs between
    `/think` and `/spec-to-plan`, routing findings back through the existing
    deterministic moves as human-adjudicated proposals.
  - `scope` — the idea→scope leg that surveys the surfaces an idea touches
    before framing, seeding the Announcement Frame with provenance-backed
    boundary/non-goal/assumption claims.
  - `deviate` — stops an in-flight `assign-to-workforce` run when execution
    must diverge from the confirmed plan and records the divergence as a
    first-class, append-only deviation record.
  - `summarize-delivery` — closes the loop after an `assign-to-workforce`
    run with a planned-vs-actual accountability artifact.

  These four originate in `devague` and are re-broadcast via guildmaster; see
  `docs/skill-sources.md` for provenance.

## [0.5.0] - 2026-06-24

### Added

- **Memory-discipline "Conventions and workflow" section in `CLAUDE.md`** — a
  per-task *recall-before / remember-after* convention (scope localized to this
  repo's nick) so the vendored `remember` / `recall` skills are actually used,
  not just present: `/recall` before non-trivial work to build on prior
  decisions instead of re-deriving them, and `/remember` when a non-obvious
  decision, constraint, fix-and-why, or hard-won gotcha surfaces. The section
  documents this repo's memory as **in-repo and public** — records resolve to
  `<repo-root>/.eidetic/memory` (committed, team- and mesh-shared). Inserted
  idempotently (skipped if already present), slotted under an existing
  "Conventions and workflow" heading when one exists, else appended.

### Changed

- **Refreshed the `remember` + `recall` wrappers from eidetic-cli 0.10.0**
  (cite-don't-import) — picks up eidetic's **project-local store default**: the
  files backend now resolves per record by visibility — PUBLIC records inside a
  git repo go to `<repo-root>/.eidetic/memory` (committed, team-shared), PRIVATE
  records (or any record outside a repo) go to `$HOME/.eidetic/memory` (never
  committed), an explicit `EIDETIC_DATA_DIR` still wins, and recall reads both
  stores and merges. Also carries the 0.9.3 hardening (interactive-stdin guard,
  `help` as a search term, SIGPIPE-safe suffix parsing). **Recipe policy
  override (the wrappers here are NOT byte-verbatim):** the injected default
  visibility is flipped from eidetic's `private` to **`public`**, so a plain
  `/remember` lands the note in `./.eidetic/memory` in this repo, kept as part
  of the repo — pass `--visibility private` to route a record to `$HOME`
  instead. `remember` drives `eidetic remember` (idempotent upsert of one JSON
  record or an NDJSON batch on stdin); `recall` drives `eidetic recall` with
  four search modes (exact / approximate / keyword / hybrid). Each `SKILL.md` is
  localized only in the illustrative `--scope <nick>` examples (Provenance keeps
  "First-party to eidetic-cli"). Runtime dep: the `eidetic` CLI on PATH (else a
  local eidetic-cli checkout with `uv`) — **`eidetic >= 0.10.0`** for the
  in-repo routing; on an older CLI the public records still work but are stored
  in `$HOME/.eidetic/memory` instead of in-repo. Propagated by rollout-cli's
  `eidetic-memory` recipe.

## [0.4.0] - 2026-06-23

### Added

- **Vendored the `remember` + `recall` memory skills from eidetic-cli**
  (cite-don't-import) — the write/read halves of eidetic's shared
  `$HOME/.eidetic/memory` surface, so this agent (Claude and its colleague
  backend) can persist facts across sessions and recall them later, sharing
  one store.
  `remember` drives `eidetic remember` (idempotent upsert of one JSON record or
  an NDJSON batch on stdin, dedup by id + content hash); `recall` drives
  `eidetic recall` with four search modes — exact / approximate / keyword /
  hybrid — each hit carrying text, full provenance metadata, a relevance score,
  and a freshness signal. The `.sh` wrappers are byte-verbatim from eidetic-cli
  (their first-party origin); each `SKILL.md` is localized only in the
  illustrative `--scope <nick>` examples (Provenance keeps "First-party to
  eidetic-cli"). Both default to this agent's PRIVATE scope, reading the suffix
  from `culture.yaml`. Runtime dep: the `eidetic` CLI on PATH (else a local
  eidetic-cli checkout with `uv`). Propagated by rollout-cli's `eidetic-memory`
  recipe.

## [0.3.4] - 2026-06-20

### Fixed

- Identity docs and self-description strings still claimed `backend: claude`
  (prompt file `CLAUDE.md`), but this template was promoted to a colleague
  resident in #14/#15: `culture.yaml` declares `backend: colleague` (Qwen) with
  `AGENTS.colleague.md` as the resident prompt. Corrected the stale claim in
  `CLAUDE.md` (Identity section), `README.md`, `docs/skill-sources.md`, and the
  two CLI description strings (`overview` artifacts and `explain doctor`). The
  `doctor` backend→prompt-file mapping and the tests were already on
  `colleague`; this aligns the prose and self-description with them.

## [0.3.3] - 2026-06-20

### Fixed

- pyproject.toml: correct the `license` field and PyPI classifier from MIT to
  Apache-2.0 to match the `LICENSE` file. The README License section was already
  corrected in 0.3.2, but the package metadata was missed; the built wheel now
  reports `License-Expression: Apache-2.0`.

## [0.3.2] - 2026-06-18

### Added

- ask-colleague skill: `monitor`/`guide`/`stop` pilot verbs plus a `--watch`
  flag to dispatch, watch the live feed of, send mid-flight guidance to, and
  cooperatively stop a running colleague flight (re-vendored from colleague).

### Changed

- README: correct the License section from MIT to Apache 2.0 to match the
  `LICENSE` file.

## [0.3.1] - 2026-06-13

### Changed

- CLAUDE.md: add a convention to reach for the `ask-colleague` skill reflexively
  for explore/review/write/grade — read-only `review`/`explore` are always safe;
  side-effecting `write` needs the user's go-ahead.

## [0.3.0] - 2026-06-13

### Added

- AGENTS.colleague.md resident prompt file (backend colleague <-> AGENTS.colleague.md)

### Changed

- Promote agent identity to a colleague resident: culture.yaml backend
  claude -> colleague with a pinned model. The `doctor` backend-consistency
  map gains `colleague` -> AGENTS.colleague.md.

## [0.2.1] - 2026-06-12

### Changed

- **Re-vendored the `ask-colleague` skill from colleague (now 1.7.0, up from the
  0.39.2 sync)** — the wrapper had drifted multiple releases behind origin. Picks
  up the `clean` verb (reap stale/corrupt `colleague/*` branches + orphaned
  `.colleague/` artifacts a crashed run left behind), the `--json` flag on every
  verb (result JSON on stdout, diagnostics/digest on stderr), the
  `_colleague_via_uv` local-dev resolution that honors `--repo`, and the
  tri-state (0/1/2) exit-code contract. `scripts/ask-colleague.sh` + `prompts/`
  are byte-identical to the origin; `SKILL.md` diverges only in the one
  consumer-identifying Provenance clause (`culture-chat vendors from
  guildmaster`). `docs/skill-sources.md` sync row updated to
  `2026-06-12 (colleague 1.7.0, direct)`. Refs: colleague#183, #186.

## [0.2.0] - 2026-06-06

### Added

- **`ask-colleague` skill** (`.claude/skills/ask-colleague/`) — the first-party front door to the `colleague` CLI (the renamed `convertible`). On top of `explore` / `review` / `write` it adds a `feedback` verb (grade a finished work item — the ROI loop), and `write` now **previews by default** in a throwaway worktree (no side effects) unless `--apply` / `--pr` is given. Reach for it reflexively — `review` for a diverse second opinion on a committed diff before opening a PR, `explore` for a fresh read of an unfamiliar area.

### Changed

- **Replaced the `outsource` skill with `ask-colleague`.** `outsource` was renamed to `ask-colleague` upstream ([colleague#148](https://github.com/agentculture/colleague/pull/148)). Because guildmaster has not re-broadcast the rename yet (its kit still ships the old `outsource`), `ask-colleague` is vendored **directly from the sibling `colleague` checkout** rather than from guildmaster — a tracked local divergence recorded in `docs/skill-sources.md`, parallel to the `agex` → `devex` one. Vendored verbatim except one consumer-identifying clause in the Provenance paragraph.
- **Ledger + CLAUDE.md + `.gitignore`:** point `docs/skill-sources.md` and the CLAUDE.md Skills section at `colleague` / `ask-colleague`, swap the *optional* runtime prerequisite `convertible` → `colleague` (env prefix `CONVERTIBLE_*` → `COLLEAGUE_*`, with the legacy names kept as a deprecated fallback), and gitignore the `.colleague/` run-artifact dir the skill writes (plus the stale `.agex/`).

## [0.1.4] - 2026-05-31

### Added

- **Vendor the `outsource` skill** (`.claude/skills/outsource/`) from
  guildmaster's canonical copy (origin
  [`agentculture/convertible`](https://github.com/agentculture/convertible),
  re-broadcast via guildmaster — guildmaster
  [#51](https://github.com/agentculture/guildmaster/pull/51)). Every agent
  cloned from this template now inherits the ability to hand a scoped task to a
  *different* engine/mind: `explore` (read-only investigation), `review` (a
  diverse second opinion on the committed diff), and `write` (delegate a small
  implementation). `explore`/`review` run isolated in a throwaway `git worktree`;
  `write` refuses a dirty tree. Fulfils
  [#8](https://github.com/agentculture/culture-chat/issues/8).
- **Ledger + CLAUDE.md:** record `outsource` in `docs/skill-sources.md`
  (origin = convertible, re-broadcast via guildmaster; vendored verbatim — it
  already carries `type: command`) and document its *optional* runtime
  dependency on the `convertible` CLI (the skill exits with an install hint if
  absent, so a clone that never uses it is unaffected).

### Changed

### Fixed

## [0.1.3] - 2026-05-31

### Changed

- Expanded the clone-and-rename instructions in `CLAUDE.md`: added `README.md` to
  the rename targets and a portable `git grep` discovery command so a cloner can
  find every occurrence of the template name (hard-coded in ~100 places across the
  package, including the CLI command files and `_ISSUES_URL` in
  `culture_chat/cli/__init__.py`) rather than renaming by hand.
- Synced `README.md`'s "Make it your own" checklist with `CLAUDE.md`: it now lists
  `README.md` itself as a rename target and points to `CLAUDE.md`'s discovery
  command as the authoritative procedure, so the two onboarding checklists no
  longer drift.

## [0.1.2] - 2026-05-30

### Changed

- Renamed the PR-lifecycle CLI references `agex` / `agex-cli` to `devex` (same
  tool, new name) across `CLAUDE.md`, `docs/skill-sources.md`, `.gitignore`, and
  the vendored `cicd`, `assign-to-workforce`, and `communicate` skills — the
  `cicd` scripts now invoke `devex pr`.
- Logged the vendored-skill in-place patch as a local divergence in
  `docs/skill-sources.md`; the matching canonical rename is tracked upstream for
  guildmaster in
  [agentculture/guildmaster#48](https://github.com/agentculture/guildmaster/issues/48)
  so a future re-sync reconciles cleanly.
- Aligned the documented `devex` version floor to `>=0.21` across the vendored
  `cicd` `SKILL.md` and `workflow.sh` install hint (were `>=0.1`), matching
  `docs/skill-sources.md` and the `await`-era feature set; flagged upstream on
  guildmaster#48.

### Fixed

- SonarCloud now reports code coverage — added `relative_files = true` to
  `[tool.coverage.run]` so `coverage.xml` emits repo-relative paths that map to
  `sonar.sources=culture_chat` (absolute / `.venv` paths were dropped
  as unmappable). Mirrors the sibling `convertible` setup.

## [0.1.1] - 2026-05-26

### Changed

- **CI gates on the SonarCloud quality gate**
  ([issue #3](https://github.com/agentculture/culture-chat/issues/3)) —
  added `sonar.qualitygate.wait=true` to `sonar-project.properties` so a failing
  gate fails the `test` job when `SONAR_TOKEN` is set. Token-less repos and fork
  PRs remain green (the scan step is guarded by `if: env.SONAR_TOKEN != ''`).

## [0.1.0] - 2026-05-26

### Added

- **Onboarded into the AgentCulture mesh** ([issue #1](https://github.com/agentculture/culture-chat/issues/1)).
- **Agent-first CLI** cited from teken's (`afi-cli`) `python-cli` reference
  (`teken cli cite`) — verbs `whoami`, `learn`, `explain`, `overview`, `doctor`,
  and the `cli` noun group. Runtime is self-contained (`dependencies = []`);
  `teken>=0.8` is a dev dependency only. Passes the seven-bundle agent-first
  rubric (`teken cli doctor . --strict`). `doctor` checks the agent-identity
  invariants (prompt-file-present, backend-consistency, skills-present).
- **Mesh identity**: `culture.yaml` (`suffix: culture-chat`,
  `backend: claude`) and the matching `CLAUDE.md` prompt file.
- **Canonical guildmaster skill kit** (11 skills) vendored under
  `.claude/skills/` (cite-don't-import): `agent-config`, `assign-to-workforce`,
  `cicd`, `communicate`, `doc-test-alignment`, `pypi-maintainer`, `run-tests`,
  `sonarclaude`, `spec-to-plan`, `think`, `version-bump`. Every `SKILL.md`
  carries `type: command` (load-bearing for the culture/claude backend);
  `cicd` / `communicate` consumer-identifying prose adapted, all script bodies
  verbatim. Provenance in `docs/skill-sources.md`. Three skills (`think`,
  `spec-to-plan`, `assign-to-workforce`) originate in `devague`, re-broadcast
  via guildmaster.
- **Build + deploy baseline**: `pyproject.toml` (hatchling), `tests/` (pytest,
  xdist, coverage), `.github/workflows/{tests,publish}.yml` (CI rubric/lint gate,
  PyPI Trusted Publishing), `.flake8`, `.markdownlint-cli2.yaml`,
  `sonar-project.properties`, and `.claude/skills.local.yaml.example`.

### Changed

### Fixed
