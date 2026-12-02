"""The context every ``culture-chat service`` verb works in: node, directories, socket."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path

from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.paths import read_node_name, server_yaml_path, socket_path, state_dir
from culture_chat.service import releases, units

#: Seconds ``start``, ``upgrade`` and ``rollback`` wait before ``is-active`` and the socket check.
SETTLE = 3.0


@dataclass
class Ctx:
    node: str
    unit_dir: Path
    root: Path
    state: Path
    socket: Path

    @property
    def names(self) -> tuple[str, str]:
        """The two units every install has: the server and the bridge."""
        return units.server_unit_name(self.node), units.bridge_unit_name(self.node)

    @property
    def optional_names(self) -> list[str]:
        """The units that exist only when the operator asked: web, embed, compact."""
        return [units.optional_unit_name(kind, self.node) for kind in units.OPTIONAL]

    @property
    def all_names(self) -> list[str]:
        """Every unit this tool manages, in start order."""
        return [*self.names, *self.optional_names]

    def installed(self) -> list[str]:
        """The unit files present, in start order (server first)."""
        return [n for n in self.all_names if (self.unit_dir / n).exists()]


def make_context(args: argparse.Namespace) -> Ctx:
    from culture_chat.store.ids import NODE_RE

    node = args.node or read_node_name()
    if not node:
        raise CliError(
            EXIT_ENV_ERROR,
            "no node name",
            f"pass --node or set server.name in {server_yaml_path()}",
        )
    if not NODE_RE.match(node):
        raise CliError(EXIT_USER_ERROR, f"not a node name: {node!r}", "use [a-z0-9]{1,32}")
    config = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(config) if config.startswith("/") else Path.home() / ".config"
    root = Path(args.root) if args.root else releases.default_root()
    if not args.allow_dev_root:
        try:
            releases.check_root(root)
        except releases.ReleaseError as err:
            raise CliError(
                EXIT_USER_ERROR, str(err), "use a durable --root, or pass --allow-dev-root"
            ) from None
    return Ctx(
        node=node,
        unit_dir=Path(args.unit_dir) if args.unit_dir else base / "systemd" / "user",
        root=root.absolute(),
        state=(Path(args.state_dir) if args.state_dir else state_dir()).absolute(),
        socket=(Path(args.socket) if args.socket else socket_path()).absolute(),
    )
