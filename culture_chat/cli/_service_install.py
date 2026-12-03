"""What ``service install`` writes: the unit texts and the secret files they name."""

from __future__ import annotations

import argparse
import os
import pwd
import shlex
from pathlib import Path

from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic
from culture_chat.cli._service_ctx import Ctx
from culture_chat.service import units
from culture_chat.service.envfiles import (
    BRIDGE_ENV,
    COMPACT_ENV,
    DATABASE_ENV,
    EMBED_ENV,
    GATEWAY_ENV,
    WEB_ENV,
    EnvFileError,
    check_env_file,
    check_private_directory,
)

#: The secret files each optional program names, by kind. The web and embed programs reach the
#: database as their own roles (migration 0005), from their own files, never ``db.env``; the
#: compact program does not touch the database (its account's secret is all ``compact.env``
#: holds).
OPTIONAL_ENV = {
    "web": (WEB_ENV,),
    "embed": (EMBED_ENV, GATEWAY_ENV),
    "compact": (COMPACT_ENV, GATEWAY_ENV),
}


def wanted(args: argparse.Namespace) -> list[str]:
    """The optional programs the operator asked for (none by default)."""
    return [kind for kind in units.OPTIONAL if getattr(args, f"with_{kind}", False)]


def server_env_files(ctx: Ctx, args: argparse.Namespace) -> tuple[Path, ...]:
    return (ctx.state / DATABASE_ENV,) if getattr(args, "database", False) else ()


def _unit_hint() -> str:
    return "use paths without spaces, % $ \\ or quotes"


def keep_listen(ctx: Ctx, args: argparse.Namespace) -> None:
    """Without ``--listen``, keep the link address of the server unit already installed.

    An install that adds a unit (``--with-web``) would otherwise write the server unit without
    its address and take the node off its links (seen on a real machine, 2026-12-03).
    """
    if args.listen:
        return
    try:
        text = (ctx.unit_dir / ctx.names[0]).read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return
    line = next((x for x in text.splitlines() if x.startswith("ExecStart=")), "")
    try:
        argv = shlex.split(line[len("ExecStart=") :])
    except ValueError:
        return
    if "--listen" in argv[:-1]:
        args.listen = argv[argv.index("--listen") + 1]
        emit_diagnostic(
            f"culture-chat: keeping the installed link address {args.listen} "
            "(pass --listen to change it)"
        )


def unit_texts(ctx: Ctx, args: argparse.Namespace) -> dict[str, str]:
    keep_listen(ctx, args)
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
        socket = web_socket(ctx, args)
        group = getattr(args, "web_proxy_group", None)
        for kind in wanted(args):
            files = tuple(ctx.state / name for name in OPTIONAL_ENV[kind])
            texts[units.optional_unit_name(kind, ctx.node)] = units.render_optional(
                kind, ctx.node, ctx.root, ctx.state, ctx.socket, files, socket, group
            )
    except units.UnitError as err:
        raise CliError(EXIT_USER_ERROR, str(err), _unit_hint()) from None
    return texts


def _checked(path: Path) -> bool:
    """Whether ``path`` is present; a :class:`CliError` (exit 1) when it is not safe."""
    try:
        return check_env_file(path)
    except EnvFileError as err:
        raise CliError(
            EXIT_USER_ERROR, str(err), f"make {path} a plain file of yours, mode 0600"
        ) from None


def check_bridge_env(ctx: Ctx) -> None:
    """Refuse an unsafe bridge secret file, as every env file; warn when it is missing."""
    path = ctx.state / BRIDGE_ENV
    if not _checked(path):
        emit_diagnostic(
            f"culture-chat: warning: {path} is missing; the bridge unit will not start until it "
            "holds CULTURE_CHAT_CREDENTIAL=<the bridge account's secret> (mode 0600)"
        )


def web_socket(ctx: Ctx, args: argparse.Namespace) -> Path:
    """The web program's socket: ``--web-socket``, else ``<state>/web.sock``."""
    return Path(args.web_socket).absolute() if args.web_socket else ctx.state / "web.sock"


def check_secret_files(ctx: Ctx, args: argparse.Namespace) -> None:
    """Refuse a secret file that is a link, another user's, or wider than 0600 (or in a
    directory others may write); warn about one that is missing. With the web unit, refuse a
    socket directory wider than 0700 (with ``--web-proxy-group``: one that is not the user's, of
    that group and at most 2750), which the web program would refuse at start.

    Only metadata is read, never the content, and no message quotes the content.
    """
    paths = set(server_env_files(ctx, args))
    for kind in wanted(args):
        paths.update(ctx.state / name for name in OPTIONAL_ENV[kind])
    for path in sorted(paths):
        if not _checked(path):
            emit_diagnostic(
                f"culture-chat: warning: {path} is missing; the unit that names it will not "
                "start until it exists (mode 0600)"
            )
    if getattr(args, "web_proxy_group", None) is not None and "web" not in wanted(args):
        raise CliError(EXIT_USER_ERROR, "--web-proxy-group needs --with-web", "add --with-web")
    if "web" in wanted(args):
        directory = web_socket(ctx, args).parent
        group = getattr(args, "web_proxy_group", None)
        if group is not None:
            _check_shared(directory, group)
            return
        try:
            check_private_directory(directory)
        except EnvFileError as err:
            raise CliError(EXIT_USER_ERROR, str(err), f"chmod 700 {directory}") from None


def _check_shared(directory: Path, group: str) -> None:
    from culture_chat.web.listen import ListenError, check_shared_directory, group_id

    try:
        check_shared_directory(directory, group_id(group))
    except ListenError as err:
        raise CliError(
            EXIT_USER_ERROR, str(err), f"make {directory} yours, of group {group}, mode 2750"
        ) from None


def lingers() -> bool:
    """Whether the user's units already start at boot (systemd's linger marker exists)."""
    directory = os.environ.get("CULTURE_CHAT_LINGER_DIR", "/var/lib/systemd/linger")
    try:
        return (Path(directory) / pwd.getpwuid(os.getuid()).pw_name).exists()
    except (KeyError, OSError):
        return False
