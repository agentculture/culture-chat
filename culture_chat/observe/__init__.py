"""What ``culture-chat service status`` and ``doctor`` say about the part two state.

Design record (culture-agents ``docs/specs/2026-12-02-d3-part-two.md``, claim c62, honesty h44):
the operator sees whether Postgres answers, how old the node's copy of people and grants is, how
many messages wait to be embedded, the last compaction per room and whether the gateway said
hold, without reading a log.

The node, the embed program and the compact program each keep one small state file in the
state directory (``files``): a few counts, ages and yes/no values with the time it was written,
never a person's email, a message or a room's content. Status and doctor only read those files
(and the node's store, read only, for the compactions): they open no connection to Postgres or
to the gateway, so they answer at once whether either is stopped or hangs. A program that is
not running is reported as not running, with when it was last seen, never as its old value
current.

- ``files``: the state files, written atomically with mode 0600, and how a reader judges one;
- ``compactions``: the last compaction per room, read from the node's store;
- ``report``: all of it in one structure, its text lines and its doctor checks.
"""
