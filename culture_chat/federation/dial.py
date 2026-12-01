"""Dialling one peer from ``peers.json``: connect, authenticate, run the link, again.

The loop backs off from 1 to 60 seconds between attempts, and starts again at 1
second after a link that ran. Nothing a peer sends ends the loop: any exception
from one attempt is logged and the loop dials again after its backoff. It ends
only when the mesh stops or the peer leaves the peers file.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from culture_chat.federation import tlsctx
from culture_chat.protocol.framing import MAX_LINE

if TYPE_CHECKING:
    from culture_chat.federation.mesh import Mesh

log = logging.getLogger(__name__)

BACKOFF_MIN, BACKOFF_MAX = 1.0, 60.0


class Dialler:
    def __init__(self, mesh: Mesh, name: str, address: tuple[str, int]):
        self.mesh, self.name, self.address = mesh, name, address
        self.stopped = False
        self.task = asyncio.create_task(self._loop(), name=f"dial {name}")

    def stop(self) -> None:
        self.stopped = True
        self.task.cancel()

    async def _loop(self) -> None:
        backoff = BACKOFF_MIN
        while not (self.stopped or self.mesh.stopping):
            try:
                ran = await self._once()
            except Exception:  # whatever the peer sent, dialling carries on
                log.exception("a link to %s failed", self.name)
                ran = False
            if ran:
                backoff = BACKOFF_MIN
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)

    async def _once(self) -> bool:
        """One attempt: wait out a link that is up, or dial; whether a link ran."""
        held = self.mesh.links.get(self.name)
        if held is not None:
            await held.done.wait()
            return True
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    self.address[0],
                    self.address[1],
                    ssl=self.mesh.context(server=False),
                    server_hostname="",
                    ssl_handshake_timeout=tlsctx.HANDSHAKE_TIMEOUT,
                    limit=MAX_LINE,
                ),
                tlsctx.HANDSHAKE_TIMEOUT * 2,
            )
        except OSError as err:  # includes ssl.SSLError and TimeoutError
            log.info("cannot reach %s: %s", self.name, err)
            return False
        try:
            link = await self.mesh.handshake(
                reader, writer, dialled_by=self.mesh.node.name, expect=self.name
            )
        except Exception:
            writer.close()
            raise
        if link is None:
            return False
        await link.run()
        return True
