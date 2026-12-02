"""Each named room's position in the node's log, kept across restarts of the embed program.

The file is ``<state>/embed-positions.json`` (:data:`POSITIONS_FILE`): one JSON object
``{"rooms": {"<room id>": <position>}}``, mode 0600, written atomically (a new file renamed over
the old), only when a position changed. It holds room ids and numbers, never a message.

The loop saves it after each pass (:meth:`Positions.save`) with each room held back to just
before its earliest message not embedded yet (waiting in the queue or set aside), so a message
read but not embedded is read again after a restart; those that already have a vector are
skipped then (``vectors.Vectors.known``). A file that cannot be read is logged and the rooms are
read from the start; a write that fails is logged and tried again at the next save. Without a
state directory the positions are kept in memory only.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from pathlib import Path

POSITIONS_FILE = "embed-positions.json"
#: The most rooms whose positions are kept (the embed mark names far fewer).
MAX_ROOMS = 10_000


class Positions:
    def __init__(self, state: Path | None, log: Callable[[str], None] | None = None):
        self._log = log or (lambda _line: None)
        self._file = None if state is None else state / POSITIONS_FILE
        self.rooms: dict[str, int] = self._load()
        self._saved = dict(self.rooms)

    def _load(self) -> dict[str, int]:
        if self._file is None:
            return {}
        try:
            doc = json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as err:
            self._log(f"{POSITIONS_FILE} could not be read ({type(err).__name__}): from the start")
            return {}
        rooms = doc.get("rooms") if isinstance(doc, dict) else None
        if not isinstance(rooms, dict):
            return {}
        return {
            k: v
            for k, v in list(rooms.items())[:MAX_ROOMS]
            if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
        }

    def save(self, held: dict[str, int]) -> None:
        """Write the positions, each room's no further than ``held`` names; the positions in
        memory are not changed."""
        rooms = {r: max(0, min(p, held.get(r, p))) for r, p in self.rooms.items()}
        if self._file is None or rooms == self._saved:
            return
        tmp = self._file.with_name(f"{self._file.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({"rooms": rooms}, sort_keys=True) + "\n")
            os.replace(tmp, self._file)
        except OSError as err:
            self._log(
                f"{POSITIONS_FILE} could not be written: {err.strerror or type(err).__name__}"
            )
            return
        self._saved = rooms
