"""Units an upgrade or a roll back rewrites: each installed unit against what the release renders.

``current`` is a symlink, so a new build runs from the same unit file; but a release may render a
unit differently (0.14.0's web unit names ``web.env`` alone where 0.13.0's also named ``db.env``,
so the web program would keep reading the node's database address and run as its owner role).
``upgrade`` therefore reads each installed unit's options back from its text (the node, the root,
the socket, the state directory, the link address, ``db.env``, the bridge's account, the web
socket), renders it as this build does, and rewrites it where the text differs, recording the
old text under ``<root>/releases/<old>/units/`` so ``rollback`` restores it. Before anything
changes, every env file a rewritten unit names must exist; a missing one stops the verb with the
names of the variables it must hold (never a value).
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic
from culture_chat.cli._service_ctx import Ctx
from culture_chat.cli._service_install import OPTIONAL_ENV
from culture_chat.service import units
from culture_chat.service.envfiles import (
    BRIDGE_ENV,
    COMPACT_ENV,
    DATABASE_ENV,
    EMBED_ENV,
    GATEWAY_ENV,
    WEB_ENV,
)
from culture_chat.service.plan import Plan, systemctl, write_unit

_AGENT, _SECRET, _DSN = "CULTURE_CHAT_AGENT", "CULTURE_CHAT_CREDENTIAL", "CULTURE_CHAT_PG_DSN"
#: What each env file must hold: the names of its variables (``NAME=value`` lines), never a value.
ENV_HOLDS = {
    BRIDGE_ENV: (_SECRET,),
    DATABASE_ENV: (_DSN,),
    WEB_ENV: (_AGENT, _SECRET, _DSN),
    EMBED_ENV: (_AGENT, _SECRET, _DSN),
    COMPACT_ENV: (_AGENT, _SECRET),
    GATEWAY_ENV: ("CULTURE_CHAT_GATEWAY_KEY",),
}
#: Said when the web unit stops naming ``db.env``: its own role must be the one it reads.
WEB_ROLE = (
    "culture-chat: the web unit no longer names db.env: the web program reads its database "
    "address only from web.env, whose CULTURE_CHAT_PG_DSN must be a login role of <database>_web "
    "(docs/database.md, 'The programs' roles'), never the node's role; the web program refuses at "
    "start, exit 2, a database role that can read people"
)


@dataclass
class Change:
    name: str
    path: Path
    old: str
    new: str


def _value(text: str, key: str) -> str | None:
    for line in text.splitlines():
        if line.startswith(key):
            return line[len(key) :].strip()
    return None


def _env_files(text: str) -> list[Path]:
    prefix = "EnvironmentFile="
    return [
        Path(line[len(prefix) :].lstrip("-"))
        for line in text.splitlines()
        if line.startswith(prefix)
    ]


def _flag(argv: list[str], flag: str) -> str | None:
    return argv[argv.index(flag) + 1] if flag in argv[:-1] else None


def _render(kind: str, node: str, text: str) -> str | None:
    """``text`` (an installed unit of ``kind``) as this build renders it with the same options;
    ``None`` when its options cannot be read back (a hand edit), and then it is left as it is."""
    exec_line = _value(text, "ExecStart=")
    if not exec_line:
        return None
    argv = shlex.split(exec_line)
    root = Path(argv[0]).parent.parent.parent  # <root>/current/bin/culture-chat
    if kind == "server":
        socket, state = _flag(argv, "--socket"), _flag(argv, "--state-dir")
        if socket is None or state is None:
            return None
        named = {p.name for p in _env_files(text)}
        env = (Path(state) / DATABASE_ENV,) if DATABASE_ENV in named else ()
        return units.render_server(
            node, root, Path(state), Path(socket), _flag(argv, "--listen"), env
        )
    socket = _value(text, "Environment=CULTURE_CHAT_SOCKET=")
    state = _value(text, "Environment=CULTURE_CHAT_STATE_DIR=")
    if socket is None or state is None:
        return None
    if kind == "bridge":
        agent = _flag(argv, "--as")
        return (
            None
            if agent is None
            else units.render_bridge(node, root, Path(state), Path(socket), agent)
        )
    files = tuple(Path(state) / name for name in OPTIONAL_ENV[kind])
    web = _flag(argv, "--listen-unix")
    return units.render_optional(
        kind,
        node,
        root,
        Path(state),
        Path(socket),
        files,
        Path(web) if web else None,
        _flag(argv, "--proxy-group"),
    )


def _kinds(ctx: Ctx) -> dict[str, str]:
    names = {"server": ctx.names[0], "bridge": ctx.names[1]}
    names.update((kind, units.optional_unit_name(kind, ctx.node)) for kind in units.OPTIONAL)
    return names


def changes(ctx: Ctx) -> list[Change]:
    """The installed units whose text this build renders differently, in start order."""
    found = []
    for kind, name in _kinds(ctx).items():
        path = ctx.unit_dir / name
        try:
            old = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        try:
            new = _render(kind, ctx.node, old)
        except units.UnitError:
            new = None
        if new is None:
            emit_diagnostic(f"culture-chat: {path} is left as it is: its options cannot be read")
        elif new != old:
            found.append(Change(name, path, old, new))
    return found


def recorded(ctx: Ctx, label: str) -> list[Change]:
    """The unit texts recorded for release ``label`` that differ from the installed ones."""
    base = ctx.root / "releases" / label / "units"
    found = []
    for name in _kinds(ctx).values():
        try:
            old = (ctx.unit_dir / name).read_text(encoding="utf-8")
            new = (base / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        if new != old:
            found.append(Change(name, ctx.unit_dir / name, old, new))
    return found


def require_env_files(found: list[Change]) -> None:
    """Stop before anything changes when a rewritten unit names an env file that is missing."""
    for change in found:
        for path in _env_files(change.new):
            if not path.exists():
                holds = ", ".join(f"{name}=..." for name in ENV_HOLDS.get(path.name, ()))
                raise CliError(
                    EXIT_USER_ERROR,
                    f"{change.name} would name {path}, which does not exist; nothing was changed",
                    f"create {path} (mode 0600) holding {holds or 'NAME=value lines'}, then run "
                    "this again (docs/service.md, 'Upgrading from 0.13.0')",
                )


def _summary(change: Change) -> str:
    old, new = change.old.splitlines(), change.new.splitlines()
    gone = [f"-{line}" for line in old if line not in new]
    added = [f"+{line}" for line in new if line not in old]
    return "; ".join(gone + added)


def rewrite_steps(plan: Plan, ctx: Ctx, found: list[Change], record: str | None) -> None:
    """Rewrite each changed unit (recording its old text for release ``record``), then reload."""
    if not found:
        return
    if any(c.name.startswith("culture-chat-web-") and DATABASE_ENV in c.old for c in found):
        emit_diagnostic(WEB_ROLE)
    for change in found:

        def rewrite(c: Change = change) -> None:
            if record is not None:
                write_unit(ctx.root / "releases" / record / "units" / c.name, c.old)
            write_unit(c.path, c.new)

        plan.add(f"rewrite {change.path} ({_summary(change)})", rewrite)
    plan.add("systemctl --user daemon-reload", lambda: systemctl("daemon-reload"))


def restore(found: list[Change]) -> None:
    """Put the old texts back (after a failed start), then reload."""
    for change in found:
        write_unit(change.path, change.old)
    if found:
        systemctl("daemon-reload", check=False)
