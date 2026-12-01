"""``culture-chat bridge`` — the run bridge between culture-agents runs and conversations."""

from __future__ import annotations

import argparse
import json
import math
import signal
import sys
from typing import Any

from culture_chat.cli._bridge_docs import COMMANDS, EXPLAIN  # noqa: F401  (re-exported)
from culture_chat.cli._chat import client_args, noun, signed_in, verb
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._output import emit_diagnostic, emit_result
from culture_chat.client import NODE_WAIT, NODE_WAIT_MAX


def _store(args: argparse.Namespace) -> Any:
    from culture_chat.bridge.store import BridgeStore

    return BridgeStore(args.state_dir, args.token_dir)


def _core(args: argparse.Namespace) -> Any:
    from culture_chat.bridge.core import CoreClient

    return CoreClient(args.core_socket, timeout=args.core_timeout)


def _core_error(err: Any) -> CliError:
    env = err.code in ("unavailable", "internal", "incompatible_version", "too_large")
    hint = (
        "start the culture-agents core, or pass --core-socket"
        if env
        else ("see: culture-chat explain bridge submit")
    )
    return CliError(EXIT_ENV_ERROR if env else EXIT_USER_ERROR, f"core: {err}", hint)


#: Reconnects in a row after ``too_large`` with no chat progress before the bridge gives up.
RECONNECTS = 3


def cmd_run(args: argparse.Namespace) -> int:
    from culture_chat.bridge.store import StoreLocked

    stop = {"now": False}

    def _stop(*_: object) -> None:
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    store = _store(args)
    try:
        with store.lock():
            _serve_until_stopped(args, store, stop)
    except StoreLocked as err:
        raise CliError(EXIT_ENV_ERROR, str(err), "stop the other bridge first") from None
    return 0


def _serve_until_stopped(args: argparse.Namespace, store: Any, stop: dict) -> None:
    """Serve; sign in again after the node closed the session as ``too_large``."""
    first, stuck, position = True, 0, store.chat_position()
    while not stop["now"]:
        if not _one_session(args, store, stop, first=first):
            return
        first = False
        stuck = stuck + 1 if store.chat_position() == position else 0
        position = store.chat_position()
        if stuck >= RECONNECTS:
            raise CliError(
                EXIT_ENV_ERROR,
                f"chat node: closed the session {RECONNECTS} times as too_large with no progress",
                "check the node's log; the bridge restarts under its unit",
            )


def _one_session(args: argparse.Namespace, store: Any, stop: dict, *, first: bool) -> bool:
    """One signed-in session; ``True`` when the node asks for a new one.

    Only the first sign-in waits for the node. A stop during that wait, or one that
    lands while the node answers the hello, ends the bridge before the core is
    contacted and before the ready line.
    """
    from culture_chat.bridge.core import CoreError
    from culture_chat.bridge.service import Bridge
    from culture_chat.client import WaitStopped

    wait = args.node_wait if first else 0.0
    try:
        with signed_in(args, wait=wait, log=emit_diagnostic, stopped=lambda: stop["now"]) as chat:
            if stop["now"]:
                return False
            bridge = Bridge(chat, _core(args), store, log=emit_diagnostic)
            try:
                bridge.start()
            except CoreError as err:
                raise _core_error(err) from None
            if first:
                _announce(args, bridge)
            return serve_session(bridge, args.poll, stop)
    except WaitStopped:
        return False


def _announce(args: argparse.Namespace, bridge: Any) -> None:
    ready = {"bridge": "ready", "as": bridge.me["id"], "node": bridge.node}
    emit_result(ready if args.json else f"bridge ready as {bridge.me['id']}", json_mode=args.json)
    sys.stdout.flush()


def serve_session(bridge: Any, poll: float, stop: dict) -> bool:
    """Step until stopped (``False``) or until the node asks for a new session (``True``).

    A chat error pushed while reading: ``too_large`` (the node closed a session whose
    output passed its buffer) means sign in again and resume from the saved chat
    position; ``suspended`` and any other code end the bridge, exit 2. A core of an
    incompatible version ends it too, exit 2.
    """
    from culture_chat.bridge.core import CoreError
    from culture_chat.client import ChatError, NodeUnavailable

    try:
        while not stop["now"]:
            bridge.step(wait=poll)
    except ChatError as err:
        if err.code == "too_large":
            emit_diagnostic("bridge: the node closed the session (too_large); signing in again")
            return True
        raise CliError(
            EXIT_ENV_ERROR,
            f"chat node: {err}",
            "the node suspended the bridge's account; see: culture-chat accounts list",
        ) from None
    except CoreError as err:
        raise _core_error(err) from None
    except (NodeUnavailable, TimeoutError) as err:
        raise CliError(
            EXIT_ENV_ERROR, f"chat node: {err}", "start the node; the bridge restarts"
        ) from None
    return False


def _no_token_warning(run_id: str) -> str:
    return (
        f"the core replayed an earlier submit of run {run_id}, and a replay carries no run "
        "token; the bridge holds none, so it cannot serve this run's replies (questions and "
        f"the result are still posted). To stop the run, on the core's host: "
        f"agents runs cancel {run_id} --without-token"
    )


def _unsaved(err: Any) -> CliError:
    run_id = err.run_id
    stop = (
        f"stop it with: agents runs cancel {run_id}"
        if err.token_saved
        else f"stop it on the core's host with: agents runs cancel {run_id} --without-token"
    )
    return CliError(EXIT_ENV_ERROR, f"{err}; the run exists ({run_id})", stop)


def cmd_submit(args: argparse.Namespace) -> int:
    from culture_chat.bridge.core import CoreError
    from culture_chat.bridge.store import StoreError
    from culture_chat.bridge.submit import SubmitError, UnsavedRun, submit

    try:
        sent = submit(
            _core(args),
            _store(args),
            owner=args.owner,
            agent_id=args.agent_id,
            harness=args.harness,
            repo=args.repo,
            task=args.task,
            room=args.room,
            thread=args.thread,
            deadline=args.deadline,
        )
    except CoreError as err:
        raise _core_error(err) from None
    except UnsavedRun as err:
        raise _unsaved(err) from None
    except (SubmitError, StoreError) as err:
        raise CliError(
            EXIT_USER_ERROR, str(err), "see: culture-chat explain bridge submit"
        ) from None
    run = sent["run"]
    shown = {"run_id": run["id"], "state": run["state"], "room": args.room, "thread": args.thread}
    shown.update(replayed=sent["replayed"], token_held=sent["token_held"])
    if not sent["token_held"]:
        shown["warning"] = _no_token_warning(run["id"])
        emit_diagnostic(f"culture-chat: {shown['warning']}")
    emit_result(shown if args.json else run["id"], json_mode=args.json)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = _store(args)
    keys = ("run_id", "owner", "room", "state", "done", "skip", "skip_detail")
    runs = [{k: r.get(k) for k in keys} for r in store.records()]
    status = {"pass_replies": store.pass_replies(), "not_passed": store.counts(), "runs": runs}
    if args.json:
        emit_result(status, json_mode=True)
    else:
        lines = [f"replies passed on: {'on' if status['pass_replies'] else 'off'}"]
        lines.append("not passed on: " + json.dumps(status["not_passed"], sort_keys=True))
        lines += [
            f"{r['run_id']} {r['state']}{' (' + r['skip'] + ')' if r['skip'] else ''}" for r in runs
        ]
        emit_result("\n".join(lines), json_mode=False)
    return 0


def cmd_replies(args: argparse.Namespace) -> int:
    store = _store(args)
    store.set_pass_replies(args.switch == "on")
    emit_result(
        {"pass_replies": store.pass_replies()} if args.json else f"replies {args.switch}",
        json_mode=args.json,
    )
    return 0


def node_wait(text: str) -> float:
    """``--node-wait``: a finite number of seconds from 0 to :data:`NODE_WAIT_MAX`."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and 0 <= value <= NODE_WAIT_MAX):
        raise argparse.ArgumentTypeError(f"takes seconds from 0 to {NODE_WAIT_MAX:g}, not {text!r}")
    return value


def _paths(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    p.add_argument("--state-dir", help="Bridge state directory (default <state>/bridge).")
    p.add_argument("--token-dir", help="Run token directory (default: the culture-agents CLI's).")
    return p


def _core_args(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    p.add_argument("--core-socket", help="culture-agents core socket (default: its XDG rule).")
    p.add_argument("--core-timeout", type=float, default=10.0, help="Seconds per core request.")
    return _paths(p)


def register(sub: argparse._SubParsersAction) -> None:
    verbs = noun(sub, "bridge", "The run bridge (see 'bridge overview').", COMMANDS)
    run = _core_args(client_args(verb(verbs, "run", "Serve runs until stopped.", cmd_run)))
    run.add_argument(
        "--node-wait",
        type=node_wait,
        default=NODE_WAIT,
        help=(
            f"Seconds to wait at start for the node, 0 to {NODE_WAIT_MAX:g} "
            f"(default {NODE_WAIT:g})."
        ),
    )
    run.add_argument("--poll", type=float, default=0.5, help="Seconds between reads of the core.")
    submit = _core_args(verb(verbs, "submit", "Submit a run for a chat identity.", cmd_submit))
    submit.add_argument("--for", dest="owner", required=True, help="Agent id that may answer.")
    submit.add_argument("--agent", dest="agent_id", required=True, help="Agent to run (mesh id).")
    submit.add_argument("--harness", required=True, help="Harness id, for example stub.")
    submit.add_argument("--repo", required=True, help="Absolute repository path on this host.")
    submit.add_argument("--task", required=True, help="The task text.")
    submit.add_argument("--room", help="Room id of the conversation (none: posts nowhere).")
    submit.add_argument("--thread", help="Thread root id within the room.")
    submit.add_argument("--deadline", help="UTC deadline, for example 2026-12-01T00:00:00Z.")
    _paths(verb(verbs, "status", "Show the switch, counts and runs.", cmd_status))
    replies = _paths(verb(verbs, "replies", "Switch passing replies on or off.", cmd_replies))
    replies.add_argument("switch", choices=("on", "off"), help="on: pass the owner's replies.")
