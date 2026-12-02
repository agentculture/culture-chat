"""The plan steps shared by the ``culture-chat service`` verbs: stop, start, build, switch."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.cli._service_ctx import Ctx
from culture_chat.service import releases, units
from culture_chat.service.plan import (
    Plan,
    StepError,
    socket_accepts,
    socket_step,
    systemctl,
    wait_active,
)
from culture_chat.service.redact import describe_failure


def finish(args: argparse.Namespace, ctx: Ctx, plan: Plan, extra: dict | None = None) -> int:
    apply = bool(args.apply)
    report = dict(extra or {}, node=ctx.node, dry_run=not apply, steps=plan.descriptions())
    if apply:
        try:
            plan.run()
        except StepError as err:
            raise CliError(
                EXIT_ENV_ERROR, describe_failure(err), "see: culture-chat explain service"
            ) from None
        except (releases.ReleaseError, units.UnitError, OSError) as err:
            raise CliError(
                EXIT_ENV_ERROR, describe_failure(err), "see: culture-chat explain service"
            ) from None
    if args.json:
        emit_result(report, json_mode=True)
    else:
        head = "applied:" if apply else "dry run, nothing changed (add --apply to do this):"
        emit_result("\n".join([head, *(f"  {s}" for s in report["steps"])]), json_mode=False)
    return 0


def stop_steps(plan: Plan, ctx: Ctx) -> None:
    present = ctx.installed()
    for name in reversed(ctx.all_names):  # dependents first: they all follow the server
        if name in present:
            plan.add(f"systemctl --user stop {name}", lambda n=name: systemctl("stop", n))


def start_steps(plan: Plan, ctx: Ctx, settle: float) -> None:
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


def build_steps(plan: Plan, ctx: Ctx, args: argparse.Namespace) -> str:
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


def say_if_empty(plan: Plan) -> None:
    if not plan.steps:
        emit_diagnostic("culture-chat: no units installed; nothing to do")


def switch_steps(
    plan: Plan,
    ctx: Ctx,
    label: str,
    old: str | None,
    keep_previous: bool,
    settle: float,
    units_change: tuple[Callable[[], None], Callable[[], None]] | None = None,
) -> None:
    """Stop, flip ``current`` (and ``previous``), start; put ``current`` back if a start fails.

    ``units_change`` is (add the steps that rewrite units, put their old texts back): its steps
    run after the stop and before the flip, and a failure puts the old texts back too."""
    flipped: list[bool] = []

    def flip() -> None:
        if old and keep_previous:
            releases.point(ctx.root, "previous", old)
        releases.point(ctx.root, "current", label)
        flipped.append(True)

    def undo() -> None:
        if units_change is not None:
            units_change[1]()
        if not flipped:
            return
        if old:
            releases.point(ctx.root, "current", old)
        for name in ctx.installed():
            systemctl("start", name, check=False)
        emit_diagnostic(f"culture-chat: the start failed; current is back on {old}")

    stop_steps(plan, ctx)
    if units_change is not None:
        units_change[0]()
    plan.add(f"point {ctx.root}/current at release {label} (was {old})", flip)
    start_steps(plan, ctx, settle)
    plan.on_failure = undo
