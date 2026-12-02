"""A read-only snapshot of the node's links, for the ``peers`` query (client protocol 2).

The seam to :mod:`culture_chat.federation`: one function over two public attributes of a
:class:`~culture_chat.federation.mesh.Mesh` (``links`` and ``diallers``), read on the event loop
and touching no file and no socket. It never reads the trust list, a key or an address, so an
answer holds nothing of them: only each neighbour's name, whether its link is up and whether it
has finished replaying to this node.
"""

from __future__ import annotations

from typing import Any


def snapshot(mesh: Any) -> list[dict[str, Any]]:
    """Every neighbour this node dials or is linked to, by name: ``name``, ``state`` (``up``
    while a link is open, ``down`` for one it dials that is not) and ``caught_up``.

    A neighbour that only dials in is listed while its link is up. The list is empty when the
    node runs no links.
    """
    found = []
    for name in sorted(set(mesh.links) | set(mesh.diallers)):
        link = mesh.links.get(name)
        up = link is not None and not link.closed
        found.append(
            {
                "name": name,
                "state": "up" if up else "down",
                "caught_up": bool(up and link.caught_up),
            }
        )
    return found
