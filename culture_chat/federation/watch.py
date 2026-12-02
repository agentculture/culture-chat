"""The operator's files as the running mesh sees them, read again when they change.

A file counts as changed when its modification time or its size differs from the
last read, so a rewrite within one tick of the clock is still seen. The mesh
checks both files every :data:`culture_chat.federation.mesh.TRUST_CHECK_EVERY`
seconds, and the trust list also at each use (each connection, event and send).

Where a neighbour's log stood before the first event of an origin this node did not trust
is kept on disk, in the store (``store/linkstate.py``, design record Decision 8).
"""

from __future__ import annotations

import logging
from pathlib import Path

from culture_chat.federation.trust import TrustError, TrustList, read_peers

log = logging.getLogger(__name__)

_UNREAD = (-1, -1)


def stamp(path: Path) -> tuple[int, int] | None:
    """(modification time in ns, size), or ``None`` when the file is missing."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


class TrustWatch:
    """The trust list; an invalid file reads as an empty list and ``valid`` false."""

    def __init__(self, path: Path):
        self.path = path
        self.trust = TrustList([])
        self.valid = True
        self._stamp: tuple[int, int] | None = _UNREAD

    def refresh(self) -> TrustList | None:
        """Read the file again if it changed; return the list held before, else ``None``."""
        now = stamp(self.path)
        if now == self._stamp:
            return None
        before = self.trust
        try:
            self.trust, self.valid = TrustList.load(self.path), True
        except ValueError:  # refuse every peer until the file is fixed
            log.exception("the trust list is invalid, every peer is refused")
            self.trust, self.valid = TrustList([]), False
        self._stamp = now
        return before


class PeersWatch:
    """The peers file; an invalid file keeps the peers read before it."""

    def __init__(self, path: Path):
        self.path = path
        self.peers: dict[str, tuple[str, int]] = {}
        self._stamp: tuple[int, int] | None = _UNREAD

    def refresh(self) -> bool:
        """Read the file again if it changed; return whether ``peers`` was replaced."""
        now = stamp(self.path)
        if now == self._stamp:
            return False
        self._stamp = now
        try:
            self.peers = dict(read_peers(self.path))
        except TrustError:
            log.exception("the peers file is invalid; the peers read before are kept")
            return False
        return True
