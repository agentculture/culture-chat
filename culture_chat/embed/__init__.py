"""``culture-chat embed``: the program that embeds the messages of the rooms the operator names.

Design record Decision 10 (culture-agents ``docs/d3/part-two-design.md``, approved 2026-12-02):
a program of its own on the node, a client of the node's socket like the bridge. It signs in with
an account that carries the ``embed`` mark, whose rooms the operator names
(``accounts embed``): the node sends it the events of those rooms and refuses everything it would
send. It embeds each new message with the gateway's lane its configuration names (``model``,
default ``gemma2-embed``) at 256 dimensions, one request at a time, and none while the gateway
says hold or its status cannot be read. Vectors go to Postgres (the ``vectors`` table, keyed by
message id, under the model's name) as the embed database role, which may only write them.
Messages are delivered whether it runs or not.

- ``config``: the configuration file (the gateway's loopback address, the pause between passes,
  the model and the prompt name);
- ``admission``: the gateway's admission signal, read as "send" or "do not send";
- ``gateway``: the gateway's HTTP API; the one module of culture-chat that opens an HTTP client
  (``tests/test_boundaries.py`` lifts the ban for it by name);
- ``follow``: the named rooms' new messages, read from the node as a stream;
- ``positions``: each room's position, kept in a small file across restarts;
- ``retry``: how often one message is tried, and the messages set aside;
- ``vectors``: the writes to Postgres;
- ``main``: the loop.

A message's text goes to the gateway and nowhere else: never into a log line or an error.
"""
