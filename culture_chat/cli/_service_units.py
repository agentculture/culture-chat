"""What systemd says of a node's units, as ``service status`` and ``doctor`` both read it.

A unit is ``not installed`` when its file is not in the unit directory; else what ``systemctl
--user is-active`` prints (``active``, ``inactive``, ``failed``, ``activating``...), or
``unknown`` when that does not answer within :data:`STATE_SECONDS`. ``doctor`` and ``status`` use
it to tell a program stopped on purpose from one that should run and does not
(``culture_chat.observe.report``), and ``uninstall`` to know which state files go with a unit.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from culture_chat.observe import files
from culture_chat.observe.report import NOT_INSTALLED
from culture_chat.service import units
from culture_chat.service.plan import systemctl_command

#: Seconds one ``is-active`` may take before its unit reads ``unknown`` (doctor answers at once).
STATE_SECONDS = 5.0

#: The state file each unit's program keeps (the bridge and the web program keep none).
STATE_FILES = {"server": files.NODE_FILE, "embed": files.EMBED_FILE, "compact": files.COMPACT_FILE}


def names(node: str) -> dict[str, str]:
    """Every unit this tool manages for ``node``, by kind, in start order."""
    found = {"server": units.server_unit_name(node), "bridge": units.bridge_unit_name(node)}
    found.update((kind, units.optional_unit_name(kind, node)) for kind in units.OPTIONAL)
    return found


def is_active(name: str) -> str:
    """What systemd says of an installed unit; ``unknown`` when it does not answer in time."""
    try:
        done = subprocess.run(
            [systemctl_command(), "--user", "is-active", name],
            capture_output=True,
            text=True,
            check=False,
            timeout=STATE_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return done.stdout.strip() or "unknown"


def states(node: str | None, unit_dir: Path) -> dict[str, str]:
    """Each unit's state by kind (``not installed`` when its file is absent); empty without a
    node name, when no unit can be named."""
    if not node:
        return {}
    return {
        kind: is_active(name) if (unit_dir / name).exists() else NOT_INSTALLED
        for kind, name in names(node).items()
    }


def default_unit_dir() -> Path:
    """Where ``service install`` writes units by default: ``$XDG_CONFIG_HOME/systemd/user``."""
    import os

    config = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(config) if config.startswith("/") else Path.home() / ".config"
    return base / "systemd" / "user"
