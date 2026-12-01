"""``culture-chat service`` — install the node and its bridge as user units, upgrade, roll back.

Every verb that changes the machine is a dry run unless ``--apply`` is given (see
``docs/service.md``). Standard library only; units are systemd user units.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path

from culture_chat.cli._chat import noun, verb
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.cli._service_docs import COMMANDS, EXPLAIN  # noqa: F401  (re-exported)
from culture_chat.paths import read_node_name, server_yaml_path, socket_path, state_dir
from culture_chat.service import releases, units
from culture_chat.service.plan import (
    Plan,
    StepError,
    socket_accepts,
    socket_step,
    systemctl,
    unit_step,
    wait_active,
    write_unit,
)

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
        return units.server_unit_name(self.node), units.bridge_unit_name(self.node)

    def installed(self) -> list[str]:
        """The unit files present, server first."""
        return [n for n in self.names if (self.unit_dir / n).exists()]


def _context(args: argparse.Namespace) -> Ctx:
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


def _finish(args: argparse.Namespace, ctx: Ctx, plan: Plan, extra: dict | None = None) -> int:
    apply = bool(args.apply)
    report = dict(extra or {}, node=ctx.node, dry_run=not apply, steps=plan.descriptions())
    if apply:
        try:
            plan.run()
        except StepError as err:
            raise CliError(EXIT_ENV_ERROR, str(err), "see: culture-chat explain service") from None
        except (releases.ReleaseError, units.UnitError, OSError) as err:
            raise CliError(EXIT_ENV_ERROR, str(err), "see: culture-chat explain service") from None
    if args.json:
        emit_result(report, json_mode=True)
    else:
        head = "applied:" if apply else "dry run, nothing changed (add --apply to do this):"
        emit_result("\n".join([head, *(f"  {s}" for s in report["steps"])]), json_mode=False)
    return 0


def _unit_texts(ctx: Ctx, args: argparse.Namespace) -> dict[str, str]:
    server, bridge = ctx.names
    try:
        texts = {
            server: units.render_server(ctx.node, ctx.root, ctx.state, ctx.socket, args.listen)
        }
        if not args.without_bridge:
            texts[bridge] = units.render_bridge(
                ctx.node, ctx.root, ctx.state, ctx.socket, args.bridge_agent
            )
    except units.UnitError as err:
        raise CliError(
            EXIT_USER_ERROR, str(err), "use paths without spaces, % $ \\ or quotes"
        ) from None
    return texts


def _check_bridge_env(ctx: Ctx) -> None:
    """Warn (never fail) when the bridge's secret file is missing or not owner-only."""
    path = ctx.state / "bridge.env"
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


def _stop(plan: Plan, ctx: Ctx) -> None:
    server, bridge = ctx.names
    present = ctx.installed()
    for name in (bridge, server):  # the bridge first: it depends on the server
        if name in present:
            plan.add(f"systemctl --user stop {name}", lambda n=name: systemctl("stop", n))


def _start(plan: Plan, ctx: Ctx, settle: float) -> None:
    present = ctx.installed()
    for name in present:
        plan.add(f"systemctl --user start {name}", lambda n=name: systemctl("start", n))
    if present:
        plan.add(
            f"wait {settle:g}s, then systemctl --user is-active {' '.join(present)}",
            lambda: wait_active(present, settle),
        )
    if ctx.names[0] in present:  # the server unit: its socket must accept, too
        plan.add(socket_step(ctx.socket), lambda: socket_accepts(ctx.socket, settle))


def _build(plan: Plan, ctx: Ctx, args: argparse.Namespace) -> str:
    wheel = Path(args.wheel).absolute()
    try:
        label = args.label or releases.label_from_wheel(wheel)
        releases.venv_dir(ctx.root, label)
    except releases.ReleaseError as err:
        raise CliError(EXIT_USER_ERROR, str(err), "pass --label NAME") from None
    extra = list(args.installer_arg or [])

    def build() -> None:
        venv = releases.build(ctx.root, wheel, label, extra)
        emit_diagnostic(f"culture-chat: built {label}: {releases.preflight(venv)}")

    plan.add(f"build release {label} from {wheel.name} in {ctx.root}/releases/{label}/venv", build)
    return label


def cmd_install(args: argparse.Namespace) -> int:
    if not args.without_bridge and not args.bridge_agent:
        raise CliError(
            EXIT_USER_ERROR,
            "the bridge unit needs the bridge's agent id",
            "pass --bridge-agent <node>-<name> (an account marked with 'accounts bridge "
            "<id> --on'), or --without-bridge",
        )
    ctx = _context(args)
    plan = Plan()
    label = _build(plan, ctx, args) if args.wheel else None
    if label:
        plan.add(
            f"point {ctx.root}/current at release {label}",
            lambda: releases.point(ctx.root, "current", label),
        )
    elif releases.read_link(ctx.root, "current") is None:
        emit_diagnostic("culture-chat: no build yet; pass --wheel, or use 'service upgrade' later")
    texts = _unit_texts(ctx, args)
    for name, text in texts.items():
        path = ctx.unit_dir / name
        plan.add(unit_step(path, text), lambda p=path, t=text: write_unit(p, t))
    plan.add("systemctl --user daemon-reload", lambda: systemctl("daemon-reload"))
    for name in texts:
        plan.add(f"systemctl --user enable {name}", lambda n=name: systemctl("enable", n))
    if not args.without_bridge:
        _check_bridge_env(ctx)
    code = _finish(args, ctx, plan, {"release": label})
    emit_diagnostic('culture-chat: to start at boot, run once: loginctl enable-linger "$USER"')
    return code


def cmd_uninstall(args: argparse.Namespace) -> int:
    ctx = _context(args)
    plan = Plan()
    present = ctx.installed()
    if present:
        _stop(plan, ctx)
        for name in present:
            plan.add(f"systemctl --user disable {name}", lambda n=name: systemctl("disable", n))
            plan.add(f"remove {ctx.unit_dir / name}", lambda n=name: (ctx.unit_dir / n).unlink())
        plan.add("systemctl --user daemon-reload", lambda: systemctl("daemon-reload"))
    else:
        emit_diagnostic("culture-chat: no units installed; nothing to remove")
    emit_diagnostic(f"culture-chat: state {ctx.state} and releases {ctx.root} are kept")
    return _finish(args, ctx, plan)


def cmd_start(args: argparse.Namespace) -> int:
    ctx = _context(args)
    plan = Plan()
    _start(plan, ctx, args.settle)
    _say_if_empty(plan)
    return _finish(args, ctx, plan)


def cmd_stop(args: argparse.Namespace) -> int:
    ctx = _context(args)
    plan = Plan()
    _stop(plan, ctx)
    _say_if_empty(plan)
    return _finish(args, ctx, plan)


def _say_if_empty(plan: Plan) -> None:
    if not plan.steps:
        emit_diagnostic("culture-chat: no units installed; nothing to do")


def _switch(
    plan: Plan, ctx: Ctx, label: str, old: str | None, keep_previous: bool, settle: float
) -> None:
    """Stop, flip ``current`` (and ``previous``), start; put ``current`` back if a start fails."""
    flipped: list[bool] = []

    def flip() -> None:
        if old and keep_previous:
            releases.point(ctx.root, "previous", old)
        releases.point(ctx.root, "current", label)
        flipped.append(True)

    def undo() -> None:
        if not flipped:
            return
        if old:
            releases.point(ctx.root, "current", old)
        for name in ctx.installed():
            systemctl("start", name, check=False)
        emit_diagnostic(f"culture-chat: the start failed; current is back on {old}")

    _stop(plan, ctx)
    plan.add(f"point {ctx.root}/current at release {label} (was {old})", flip)
    _start(plan, ctx, settle)
    plan.on_failure = undo


def cmd_upgrade(args: argparse.Namespace) -> int:
    ctx = _context(args)
    old = releases.read_link(ctx.root, "current")
    if old is None:
        raise CliError(
            EXIT_USER_ERROR,
            f"no build installed under {ctx.root}",
            "run 'service install --wheel W'",
        )
    plan = Plan()
    label = _build(plan, ctx, args)
    if label == old:
        raise CliError(
            EXIT_USER_ERROR, f"release {label} is already current", "pass a newer wheel or --label"
        )
    _switch(plan, ctx, label, old, keep_previous=True, settle=args.settle)
    return _finish(args, ctx, plan, {"from": old, "to": label})


def cmd_rollback(args: argparse.Namespace) -> int:
    ctx = _context(args)
    old = releases.read_link(ctx.root, "current")
    target = args.to or releases.read_link(ctx.root, "previous")
    if old is None or target is None:
        raise CliError(
            EXIT_USER_ERROR,
            "there is no older build to return to",
            "see: culture-chat service status",
        )
    if target not in releases.labels(ctx.root):
        raise CliError(
            EXIT_USER_ERROR, f"no release {target!r}", "see: culture-chat service status"
        )
    plan = Plan()
    _switch(plan, ctx, target, old, keep_previous=True, settle=args.settle)
    return _finish(args, ctx, plan, {"from": old, "to": target})


def cmd_status(args: argparse.Namespace) -> int:
    ctx = _context(args)
    state = {}
    for name in ctx.names:
        if (ctx.unit_dir / name).exists():
            state[name] = systemctl("is-active", name, check=False).stdout.strip() or "unknown"
        else:
            state[name] = "not installed"
    report = {
        "node": ctx.node,
        "current": releases.read_link(ctx.root, "current"),
        "previous": releases.read_link(ctx.root, "previous"),
        "releases": releases.labels(ctx.root),
        "units": state,
    }
    if args.json:
        emit_result(report, json_mode=True)
    else:
        lines = [f"node {ctx.node}: current {report['current']}, previous {report['previous']}"]
        lines += [f"  {k}: {v}" for k, v in state.items()]
        emit_result("\n".join(lines), json_mode=False)
    return 0


def _common(p: argparse.ArgumentParser, *, applies: bool = True) -> argparse.ArgumentParser:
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


def _settle(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    p.add_argument(
        "--settle",
        type=float,
        default=SETTLE,
        help=f"Seconds to wait after start before 'is-active' (default {SETTLE:g}).",
    )
    return p


def _wheel(p: argparse.ArgumentParser, *, required: bool) -> None:
    p.add_argument("--wheel", required=required, help="The culture-chat wheel to install.")
    p.add_argument("--label", help="Release name (default: the wheel's version).")
    p.add_argument("--installer-arg", action="append", help="Extra argument for 'pip install'.")


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(
        sub,
        "service",
        "Install the node and bridge as user units (see 'service overview').",
        COMMANDS,
    )
    install = _common(
        verb(verbs, "install", "Install both units, and a build with --wheel.", cmd_install)
    )
    _wheel(install, required=False)
    install.add_argument("--bridge-agent", help="The bridge's agent id (required with the bridge).")
    install.add_argument(
        "--without-bridge", action="store_true", help="Install the server unit only."
    )
    install.add_argument("--listen", help="Link listen address <ip>:<port> for the server unit.")
    _common(verb(verbs, "uninstall", "Remove both units; state and releases stay.", cmd_uninstall))
    _settle(_common(verb(verbs, "start", "Start the server, then the bridge.", cmd_start)))
    _common(verb(verbs, "stop", "Stop the bridge, then the server.", cmd_stop))
    _wheel(
        _settle(
            _common(verb(verbs, "upgrade", "Install a newer build and switch to it.", cmd_upgrade))
        ),
        required=True,
    )
    p = _settle(_common(verb(verbs, "rollback", "Return to the previous build.", cmd_rollback)))
    p.add_argument("--to", help="Release to return to (default: the previous one).")
    _common(
        verb(verbs, "status", "Show builds and unit states (read-only).", cmd_status), applies=False
    )
