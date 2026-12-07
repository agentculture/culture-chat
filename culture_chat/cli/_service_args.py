"""The argparse options of the ``culture-chat service`` verbs."""

from __future__ import annotations

import argparse

from culture_chat.cli._numbers import seconds
from culture_chat.cli._service_ctx import SETTLE

#: The most seconds ``--settle`` waits.
MAX_SETTLE = 600.0


def common(p: argparse.ArgumentParser, *, applies: bool = True) -> argparse.ArgumentParser:
    p.add_argument("--node", help="Node name (default: server.name in server.yaml).")
    p.add_argument("--unit-dir", help="Where the units go (default: ~/.config/systemd/user).")
    p.add_argument("--root", help="Releases directory (default: ~/.local/share/culture-chat).")
    p.add_argument("--state-dir", help="Node state directory the units pass to the server.")
    p.add_argument("--socket", help="Node socket the units use.")
    p.add_argument("--allow-dev-root", action="store_true", help="Allow a root inside a .venv.")
    p.set_defaults(apply=False)
    if applies:
        p.add_argument(
            "--apply", action="store_true", help="Change this machine (default: dry run)."
        )
    return p


def settle(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    p.add_argument(
        "--settle",
        type=seconds(low=0, high=MAX_SETTLE),
        default=SETTLE,
        help=(
            f"Seconds to wait after start before 'is-active', 0 to {MAX_SETTLE:g} "
            f"(default {SETTLE:g})."
        ),
    )
    return p


def wheel(p: argparse.ArgumentParser, *, required: bool) -> None:
    p.add_argument("--wheel", required=required, help="The culture-chat wheel to install.")
    p.add_argument("--label", help="Release name (default: the wheel's version).")
    p.add_argument("--installer-arg", action="append", help="Extra argument for 'pip install'.")


def install_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--bridge-agent", help="The bridge's agent id (required with the bridge).")
    p.add_argument("--without-bridge", action="store_true", help="Install the server unit only.")
    p.add_argument("--listen", help="Link listen address <ip>:<port> for the server unit.")
    p.add_argument(
        "--database",
        action="store_true",
        help="The server unit also reads <state>/db.env (database address and password).",
    )
    p.add_argument(
        "--with-web",
        action="store_true",
        help="Also install the web unit (off by default; needs <state>/web.env).",
    )
    p.add_argument(
        "--with-embed",
        action="store_true",
        help="Also install the embed unit (off by default; needs embed.env and gateway.env).",
    )
    p.add_argument(
        "--with-compact",
        action="store_true",
        help="Also install the compact unit (off by default; needs compact.env, gateway.env).",
    )
    p.add_argument("--web-socket", help="Unix socket of the web unit (default: <state>/web.sock).")
    p.add_argument(
        "--web-proxy-group",
        help="Group whose members may reach the web socket too (a proxy that is another user).",
    )
