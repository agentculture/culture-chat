"""A blocking client session for a person, opened by an account with the web mark.

Client protocol 2 (``docs/protocol/client-v2.md``): the web-marked account signs in with its
own secret and names the person and the proof it checked; the node accepts the person only
when its registry lists them approved, and signs the person's events. Everything after the
welcome is :class:`~culture_chat.client.Client`'s. The web program's own client, which does not
block, is ``culture_chat/aio_client.py``; this one serves tests and simple tools. Standard
library only.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from culture_chat import __version__
from culture_chat.client import ChatError, Client, as_participant
from culture_chat.paths import socket_path as default_socket_path
from culture_chat.query_client import Queries

PROTOCOL = 2
PROOFS = ("private_network", "password_code")


class PersonClient(Queries, Client):
    """A person's session: :meth:`connect_person`, then the requests of :class:`Client`."""

    person = ""
    proof = ""

    @classmethod
    def connect_person(
        cls,
        account: str,
        credential: str,
        person: str,
        *,
        proof: str = "private_network",
        socket_path: str | Path | None = None,
        timeout: float = 30.0,
    ) -> PersonClient:
        """Open a session for ``person`` (an email) as the web-marked ``account``."""
        if proof not in PROOFS:
            raise ValueError(f"a proof is one of {', '.join(PROOFS)}")
        path = Path(socket_path) if socket_path else default_socket_path()
        client = cls(cls._dial(path, timeout), account, credential, path, timeout)
        client.person, client.proof = person.lower(), proof
        try:
            client._hello()
        except BaseException:
            client.close()
            raise
        return client

    def _hello(self) -> None:
        self._write(
            {
                "frame": "hello",
                "protocol": PROTOCOL,
                "as": {"kind": "agent", "id": self._agent},
                "credential": self._credential,
                "person": {"email": self.person, "proof": self.proof},
                "software": f"culture-chat-person {__version__}"[:64],
            }
        )
        frame = self._read(time.monotonic() + self.timeout)
        if frame.get("frame") == "error":
            raise ChatError(frame.get("code", "invalid"), frame.get("detail", ""))
        if frame.get("frame") != "welcome":
            raise ChatError("invalid", f"expected welcome, got {frame.get('frame')!r}")
        self.welcome = frame

    # -- what names the participant: the person, not the account -----------------------

    def leave(self, room: str, *, participant: str | None = None, reason: str | None = None) -> str:
        return super().leave(room, participant=participant or self.person, reason=reason)

    def set_presence(self, state: str, *, status: str | None = None) -> str:
        data: dict[str, Any] = {"participant": as_participant(self.person), "state": state}
        if status is not None:
            data["status"] = status
        return self.send("presence.update", data)

    def history(self, room: str, *, after: int = 0) -> list[dict[str, Any]]:
        raise NotImplementedError("read a person's history on this session with subscribe")
