"""``culture-chat service`` — install the node, its bridge and the optional programs as user units.

Every verb that changes the machine is a dry run unless ``--apply`` is given (see
``docs/service.md``). Standard library only; units are systemd user units. The web, embed
and compact programs are off unless ``install --with-<name>`` asks for them.
"""

from __future__ import annotations

import argparse

from culture_chat.cli import _service_units as service_units
from culture_chat.cli import _service_upgrade as service_upgrade
from culture_chat.cli._chat import noun, verb
from culture_chat.cli._errors import EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.cli._service_args import common, install_options, settle, wheel
from culture_chat.cli._service_ctx import SETTLE, make_context  # noqa: F401  (SETTLE re-exported)
from culture_chat.cli._service_docs import COMMANDS, EXPLAIN  # noqa: F401  (re-exported)
from culture_chat.cli._service_install import (
    check_bridge_env,
    check_secret_files,
    lingers,
    unit_texts,
)
from culture_chat.cli._service_steps import (
    build_steps,
    finish,
    say_if_empty,
    start_steps,
    stop_steps,
    switch_steps,
)
from culture_chat.observe import report as part_two
from culture_chat.service import releases
from culture_chat.service.plan import Plan, systemctl, unit_step, write_unit


def cmd_install(args: argparse.Namespace) -> int:
    if not args.without_bridge and not args.bridge_agent:
        raise CliError(
            EXIT_USER_ERROR,
            "the bridge unit needs the bridge's agent id",
            "pass --bridge-agent <node>-<name> (an account marked with 'accounts bridge "
            "<id> --on'), or --without-bridge",
        )
    ctx = make_context(args)
    check_secret_files(ctx, args)
    plan = Plan()
    label = build_steps(plan, ctx, args) if args.wheel else None
    if label:
        plan.add(
            f"point {ctx.root}/current at release {label}",
            lambda: releases.point(ctx.root, "current", label),
        )
    elif releases.read_link(ctx.root, "current") is None:
        emit_diagnostic("culture-chat: no build yet; pass --wheel, or use 'service upgrade' later")
    texts = unit_texts(ctx, args)
    for name, text in texts.items():
        path = ctx.unit_dir / name
        plan.add(unit_step(path, text), lambda p=path, t=text: write_unit(p, t))
    plan.add("systemctl --user daemon-reload", lambda: systemctl("daemon-reload"))
    for name in texts:
        plan.add(f"systemctl --user enable {name}", lambda n=name: systemctl("enable", n))
    if not args.without_bridge:
        check_bridge_env(ctx)
    code = finish(args, ctx, plan, {"release": label})
    if not lingers():
        emit_diagnostic('culture-chat: to start at boot, run once: loginctl enable-linger "$USER"')
    return code


def cmd_uninstall(args: argparse.Namespace) -> int:
    ctx = make_context(args)
    plan = Plan()
    present = ctx.installed()
    if present:
        stop_steps(plan, ctx)
        for name in present:
            plan.add(f"systemctl --user disable {name}", lambda n=name: systemctl("disable", n))
            plan.add(f"remove {ctx.unit_dir / name}", lambda n=name: (ctx.unit_dir / n).unlink())
        plan.add("systemctl --user daemon-reload", lambda: systemctl("daemon-reload"))
        state_file_steps(plan, ctx, present)
    else:
        emit_diagnostic("culture-chat: no units installed; nothing to remove")
    emit_diagnostic(f"culture-chat: state {ctx.state} and releases {ctx.root} are kept")
    return finish(args, ctx, plan)


def state_file_steps(plan: Plan, ctx, present: list[str]) -> None:
    """Remove the state files of the programs whose units go (status and doctor would show a
    removed program as stopped forever); a file already gone is fine."""
    for kind, name in service_units.names(ctx.node).items():
        state_file = service_units.STATE_FILES.get(kind)
        if name in present and state_file is not None:
            path = ctx.state / state_file
            plan.add(f"remove {path}", lambda p=path: p.unlink(missing_ok=True))


def cmd_start(args: argparse.Namespace) -> int:
    ctx = make_context(args)
    plan = Plan()
    start_steps(plan, ctx, args.settle)
    say_if_empty(plan)
    return finish(args, ctx, plan)


def cmd_stop(args: argparse.Namespace) -> int:
    ctx = make_context(args)
    plan = Plan()
    stop_steps(plan, ctx)
    say_if_empty(plan)
    return finish(args, ctx, plan)


def cmd_upgrade(args: argparse.Namespace) -> int:
    ctx = make_context(args)
    old = releases.read_link(ctx.root, "current")
    if old is None:
        raise CliError(
            EXIT_USER_ERROR,
            f"no build installed under {ctx.root}",
            "run 'service install --wheel W'",
        )
    plan = Plan()
    label = build_steps(plan, ctx, args)
    if label == old:
        raise CliError(
            EXIT_USER_ERROR, f"release {label} is already current", "pass a newer wheel or --label"
        )
    found = service_upgrade.changes(ctx)
    service_upgrade.require_env_files(found)
    switch_steps(
        plan, ctx, label, old, keep_previous=True, settle=args.settle,
        units_change=_units_change(plan, ctx, found, old),
    )  # fmt: skip
    return finish(args, ctx, plan, {"from": old, "to": label})


def _units_change(plan: Plan, ctx, found: list, record: str | None) -> tuple:
    """Rewrite the units whose text differs (recording the old texts for release ``record``),
    and put them back when a start fails (``switch_steps``)."""
    return (
        lambda: service_upgrade.rewrite_steps(plan, ctx, found, record),
        lambda: service_upgrade.restore(found),
    )


def cmd_rollback(args: argparse.Namespace) -> int:
    ctx = make_context(args)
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
    found = service_upgrade.recorded(ctx, target)  # the texts the upgrade from it replaced
    service_upgrade.require_env_files(found)
    switch_steps(
        plan, ctx, target, old, keep_previous=True, settle=args.settle,
        units_change=_units_change(plan, ctx, found, old),
    )  # fmt: skip
    return finish(args, ctx, plan, {"from": old, "to": target})


def cmd_status(args: argparse.Namespace) -> int:
    ctx = make_context(args)
    by_kind = service_units.states(ctx.node, ctx.unit_dir)
    state = {}
    for kind, name in service_units.names(ctx.node).items():
        # an optional unit that was never asked for is not listed
        if by_kind[kind] != part_two.NOT_INSTALLED or name in ctx.names:
            state[name] = by_kind[kind]
    report = {
        "node": ctx.node,
        "current": releases.read_link(ctx.root, "current"),
        "previous": releases.read_link(ctx.root, "previous"),
        "releases": releases.labels(ctx.root),
        "units": state,
        "part_two": part_two.collect(ctx.state, units=by_kind),
    }
    if args.json:
        emit_result(report, json_mode=True)
    else:
        lines = [f"node {ctx.node}: current {report['current']}, previous {report['previous']}"]
        lines += [f"  {k}: {v}" for k, v in state.items()]
        lines += [f"  {line}" for line in part_two.lines(report["part_two"])]
        emit_result("\n".join(lines), json_mode=False)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(
        sub,
        "service",
        "Install the node and bridge as user units (see 'service overview').",
        COMMANDS,
    )
    install = common(
        verb(verbs, "install", "Install both units, and a build with --wheel.", cmd_install)
    )
    wheel(install, required=False)
    install_options(install)
    common(
        verb(
            verbs,
            "uninstall",
            "Remove the units and their state files; the rest stays.",
            cmd_uninstall,
        )
    )
    settle(common(verb(verbs, "start", "Start the server, then the bridge.", cmd_start)))
    common(verb(verbs, "stop", "Stop the bridge, then the server.", cmd_stop))
    wheel(
        settle(
            common(verb(verbs, "upgrade", "Install a newer build and switch to it.", cmd_upgrade))
        ),
        required=True,
    )
    p = settle(common(verb(verbs, "rollback", "Return to the previous build.", cmd_rollback)))
    p.add_argument("--to", help="Release to return to (default: the previous one).")
    common(
        verb(verbs, "status", "Show builds and unit states (read-only).", cmd_status), applies=False
    )
