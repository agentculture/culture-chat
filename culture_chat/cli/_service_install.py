"""What ``service install`` writes: the unit texts and the secret files they name."""

from __future__ import annotations

import argparse
from pathlib import Path

from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic
from culture_chat.cli._service_ctx import Ctx
from culture_chat.service import units
from culture_chat.service.envfiles import (
    BRIDGE_ENV,
    DATABASE_ENV,
    GATEWAY_ENV,
    WEB_ENV,
    EnvFileError,
    check_env_file,
)

#: The secret files each optional program names, by kind.
OPTIONAL_ENV = {
    "web": (DATABASE_ENV, WEB_ENV),
    "embed": (DATABASE_ENV, GATEWAY_ENV),
    "compact": (GATEWAY_ENV,),
}


def wanted(args: argparse.Namespace) -> list[str]:
    """The optional programs the operator asked for (none by default)."""
    return [kind for kind in units.OPTIONAL if getattr(args, f"with_{kind}", False)]


def server_env_files(ctx: Ctx, args: argparse.Namespace) -> tuple[Path, ...]:
    return (ctx.state / DATABASE_ENV,) if getattr(args, "database", False) else ()


def _unit_hint() -> str:
    return "use paths without spaces, % $ \\ or quotes"


def unit_texts(ctx: Ctx, args: argparse.Namespace) -> dict[str, str]:
    server, bridge = ctx.names
    try:
        texts = {
            server: units.render_server(
                ctx.node, ctx.root, ctx.state, ctx.socket, args.listen, server_env_files(ctx, args)
            )
        }
        if not args.without_bridge:
            texts[bridge] = units.render_bridge(
                ctx.node, ctx.root, ctx.state, ctx.socket, args.bridge_agent
            )
        web_socket = Path(args.web_socket).absolute() if args.web_socket else ctx.state / "web.sock"
        for kind in wanted(args):
            files = tuple(ctx.state / name for name in OPTIONAL_ENV[kind])
            texts[units.optional_unit_name(kind, ctx.node)] = units.render_optional(
                kind, ctx.node, ctx.root, ctx.state, ctx.socket, files, web_socket
            )
    except units.UnitError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _unit_hint()) from None
    return texts


def check_bridge_env(ctx: Ctx) -> None:
    """Warn (never fail) when the bridge's secret file is missing or not owner-only."""
    path = ctx.state / BRIDGE_ENV
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        emit_diagnostic(
            f"culture-chat: warning: {path} is missing; the bridge unit will not start until it "
            "holds CULTURE_CHAT_CREDENTIAL=<the bridge account's secret> (mode 0600)"
        )
        return
    if mode != 0o600:
        emit_diagnostic(f"culture-chat: warning: {path} has mode {mode:04o}; make it 0600")


def check_secret_files(ctx: Ctx, args: argparse.Namespace) -> None:
    """Refuse a database or gateway file wider than 0600; warn about one that is missing.

    Only the mode is read, never the content, and no message quotes the content.
    """
    paths = {p for p in server_env_files(ctx, args)}
    for kind in wanted(args):
        paths.update(ctx.state / name for name in OPTIONAL_ENV[kind])
    for path in sorted(paths):
        try:
            present = check_env_file(path)
        except EnvFileError as err:
            raise CliError(EXIT_USER_ERROR, str(err), f"chmod 600 {path}") from None
        if not present:
            emit_diagnostic(
                f"culture-chat: warning: {path} is missing; the unit that names it will not "
                "start until it exists (mode 0600)"
            )
