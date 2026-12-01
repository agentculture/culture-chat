"""Links between nodes (protocol v1, "The link protocol", "Transport").

A link is one TLS 1.3 connection between two nodes, both sides authenticated
by their Ed25519 node key against the other's local trust list, carrying one
JSON frame per line. An event that arrives over a link is checked
(:mod:`.checks`) and then enters the node through
:meth:`culture_chat.server.node.Node.commit` with that neighbour's cursor, the
same store-then-deliver step a local client's event takes.

Off unless the operator gives a listen address or a peers file names a node
to dial. Imports ``cryptography`` (certificates, in :mod:`.certs`); the client
and the CLI never import this package at module load.
"""
