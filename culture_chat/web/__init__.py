"""The web program (``culture-chat web``): the browser-facing edge of the chat.

Design record Decision 2: a program of its own beside the node and the bridge, in this package,
which imports nothing from the node (``server``, ``federation``, ``store``, ``bridge``;
``tests/test_web_boundaries.py``), so it can be moved out later. It speaks HTTP/1.1 on asyncio
over a Unix socket only (``listen.py``, ``httpio.py``, ``server.py``), proves who a person is by
the private network proxy's statement (``identity.py``), keeps browser sessions as hashes in
Postgres (``sessions.py``), refuses what another site could make a browser send (``guard.py``),
and holds one node session per signed-in person (``people.py``, over
``culture_chat/aio_client.py``). Routes are modules of ``routes/`` (``app.py``). ``docs/web.md``
describes it. Standard library only, plus the database package for its sessions.
"""
