"""``culture-chat compact``: the program that compacts the rooms the operator names.

Design record Decision 11 (culture-agents ``docs/d3/part-two-design.md``, approved 2026-12-02):
a compaction never removes or rewrites a message. It is one more signed event, ``room.compaction``,
that names the stretch of a room's conversation it covers (its first and last message), the model
that wrote it and the text the stretch was compressed to. This program writes it, on the room's
home node only, signed in with an account that carries the ``compactor`` mark, whose rooms the
operator names (``accounts compactor``). It asks the gateway's chat model, one request at a time
and none while the gateway says hold or its status cannot be read.

Who may ask: the operator (``culture-chat rooms compact`` and the page's "Compact now", which
write an ask, ``asks``), and the program itself when a room's load passes its budget. An agent of
the room asking through the node is not built (planned): the client protocol names no frame for it.

- ``load``: a room's context and its load (shared with the page); pure;
- ``asks``: the asks that wait, files in the state directory; pure;
- ``config``: the configuration file (the gateway, the model, the budgets);
- ``gateway``: the chat request; with ``embed/gateway.py`` the only HTTP clients of culture-chat;
- ``stretch``: the instructions and the stretch as the model is given them;
- ``main``: the loop.
"""
