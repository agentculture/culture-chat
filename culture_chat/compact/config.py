"""The compact program's configuration: the gateway, the model, and each room's budget.

The operator writes it as a JSON file (``<state>/compact.json`` unless ``--config`` names
another), holding no secret::

    {
      "gateway": "http://127.0.0.1:4000",
      "model": "<the gateway's chat model>",
      "interval_s": 5,
      "keep": 10,
      "budget": {"messages": 400, "chars": 120000},
      "rooms": {"thor.<epoch>.2": {"messages": 200, "chars": 60000}},
      "request": {"messages": 200, "chars": 60000}
    }

- ``gateway``: the model gateway's loopback address, checked as the embed program checks it
  (``culture_chat.embed.config.loopback``): ``http://<loopback ip>:<port>`` and nothing more.
- ``model``: the gateway's chat model, as the gateway names it. Required: design record Decision
  11 says "the gateway's chat model" and names none, so the operator names it (NOT VERIFIED
  against a live gateway).
- ``interval_s`` (1 to 3600, default 5): the pause between two passes.
- ``keep`` (0 to 1000, default 10): the newest messages a compaction leaves out of its stretch.
  Every room's ``messages`` budget must be at least ``keep``: a smaller one would pass its budget
  with nothing to compact, every pass; such a file is refused. (A ``chars`` budget passed by
  ``keep`` messages or fewer cannot be refused ahead, since a message holds up to 16,000
  characters and the default budget would be refused too: the program then says "nothing to
  compact" once for that room until its load changes.)
- ``budget`` (default 400 messages and 120,000 characters) and ``rooms``: the budget of every
  room, and of the rooms named here. Each measure is 1 to 10,000,000.
- ``request`` (default 200 messages and 60,000 characters): the most one compaction compresses;
  a longer stretch is compacted over several passes.

The web program reads the budgets from the same file (:func:`budgets`) to show a room's load
against its budget. The rooms the program may compact are not here: they are its account's
``compactor`` mark on the node (``accounts compactor``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from culture_chat.compact.load import Budget
from culture_chat.embed.config import ConfigError, loopback

INTERVAL = 5.0
KEEP = 10
REQUEST = Budget(messages=200, chars=60_000)
MEASURE = (1, 10_000_000)
_KEYS = {"gateway", "model", "interval_s", "keep", "budget", "rooms", "request"}


@dataclass(frozen=True)
class Budgets:
    default: Budget = field(default_factory=Budget)
    rooms: dict[str, Budget] = field(default_factory=dict)

    def of(self, room: str) -> Budget:
        return self.rooms.get(room, self.default)


@dataclass(frozen=True)
class CompactConfig:
    gateway: tuple[str, int]
    model: str
    interval_s: float = INTERVAL
    keep: int = KEEP
    budgets: Budgets = field(default_factory=Budgets)
    request: Budget = REQUEST


def _whole(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{name} is a whole number from {low} to {high}")
    return value


def _budget(value: Any, name: str, default: Budget) -> Budget:
    if not isinstance(value, dict) or set(value) - {"messages", "chars"}:
        raise ConfigError(f"{name} is an object with messages and chars")
    low, high = MEASURE
    messages = _whole(value.get("messages", default.messages), f"{name}.messages", low, high)
    chars = _whole(value.get("chars", default.chars), f"{name}.chars", low, high)
    return Budget(messages, chars)


def parse_budgets(data: dict[str, Any]) -> Budgets:
    default = _budget(data.get("budget", {}), "budget", Budget())
    rooms = data.get("rooms", {})
    if not isinstance(rooms, dict):
        raise ConfigError("rooms is an object of room ids")
    from culture_chat.compact.asks import is_room

    named: dict[str, Budget] = {}
    for room, value in rooms.items():
        if not is_room(room):
            raise ConfigError(f"rooms names {room[:80]!r}, which is not a room id")
        named[room] = _budget(value, f"rooms.{room}", default)
    return Budgets(default, named)


def parse(data: object) -> CompactConfig:
    if not isinstance(data, dict):
        raise ConfigError("the configuration is a JSON object")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise ConfigError(
            f"unknown key(s): {', '.join(unknown)} (the rooms it compacts are the account's "
            "compactor mark: culture-chat accounts compactor)"
        )
    model = data.get("model")
    if not isinstance(model, str) or not 1 <= len(model) <= 200 or not model.isprintable():
        raise ConfigError("model is the gateway's chat model, 1 to 200 printable characters")
    interval = data.get("interval_s", INTERVAL)
    if isinstance(interval, bool) or not isinstance(interval, (int, float)):
        raise ConfigError("interval_s is a number of seconds")
    if not 1 <= interval <= 3600:
        raise ConfigError("interval_s is 1 to 3600 seconds")
    keep = _whole(data.get("keep", KEEP), "keep", 0, 1000)
    found = parse_budgets(data)
    _keep_fits(keep, found)
    return CompactConfig(
        gateway=loopback(data.get("gateway")),
        model=model,
        interval_s=float(interval),
        keep=keep,
        budgets=found,
        request=_budget(data.get("request", {}), "request", REQUEST),
    )


def _keep_fits(keep: int, found: Budgets) -> None:
    named = [("budget", found.default), *((f"rooms.{r}", b) for r, b in found.rooms.items())]
    for name, budget in named:
        if budget.messages < keep:
            raise ConfigError(
                f"{name}.messages ({budget.messages}) is below keep ({keep}): the room would "
                "pass its budget with nothing to compact; raise the budget or lower keep"
            )


def _read(path: Path) -> object:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{path} is missing: it names the gateway and its chat model") from None
    except OSError as err:
        raise ConfigError(f"{path} cannot be read: {err.strerror or err}") from None
    try:
        return json.loads(text)
    except ValueError:
        raise ConfigError(f"{path} is not JSON") from None


def load(path: Path) -> CompactConfig:
    """The configuration in ``path``; a missing file is an error (the gateway has no default)."""
    return parse(_read(path))


def budgets(path: Path) -> Budgets:
    """The budgets in ``path`` for the page: the defaults when the file is missing or cannot be
    used (the compact program itself refuses such a file at its start, exit 1)."""
    try:
        data = _read(path)
        return parse_budgets(data) if isinstance(data, dict) else Budgets()
    except ConfigError:
        return Budgets()
