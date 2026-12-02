"""Shared plumbing of the chat verb groups: noun parsers, signing in, and error mapping.

A client verb signs in as ``--as`` (else ``$CULTURE_CHAT_AGENT``) with the
secret from ``--credential-file`` (else ``$CULTURE_CHAT_CREDENTIAL``). The
secret is never taken as a command-line value, where other users could read it.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from culture_chat.cli._commands.overview import emit_overview
from culture_chat.cli._errors import EXIT_ENV_ERROR, EXIT_USER_ERROR, CliError
from culture_chat.cli._text import visible

_JSON_HELP = "Emit structured JSON."

_REMEDIES = {
    "unauthenticated": "check --as / CULTURE_CHAT_AGENT and the secret 'accounts add' printed",
    "suspended": "ask the node's operator to reactivate the account",
    "unknown_room": "use the room id that 'rooms create' printed",
    "not_member": "join first: culture-chat rooms join <room>",
    "not_permitted": "only the participant, the root's sender or the room's owner may do this",
    "thread_closed": "post outside the thread, or open a new one",
    "too_large": "send a shorter text",
}


def noun(
    sub: argparse._SubParsersAction,
    name: str,
    help_text: str,
    commands: list[tuple[tuple[str, ...], str]],
) -> argparse._SubParsersAction:
    """A noun parser whose bare form and ``overview`` verb describe its verbs."""

    def overview(args: argparse.Namespace) -> int:
        items = [f"{' '.join(path)} — {summary}" for path, summary in commands]
        sections = [{"title": "Verbs", "items": items}]
        emit_overview(f"culture-chat {name}", sections, json_mode=bool(args.json))
        return 0

    p = sub.add_parser(name, help=help_text)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(func=overview, json=False)
    verbs = p.add_subparsers(dest=f"{name}_command", parser_class=type(p))
    ov = verbs.add_parser("overview", help=f"Describe the {name} verbs.")
    ov.add_argument("--json", action="store_true", help=_JSON_HELP)
    ov.set_defaults(func=overview)
    return verbs


def verb(
    verbs: argparse._SubParsersAction, name: str, help_text: str, func: Callable[..., Any]
) -> argparse.ArgumentParser:
    p = verbs.add_parser(name, help=help_text)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(func=func)
    return p


def client_args(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    p.add_argument("--as", dest="agent", help="Agent mesh id (default: $CULTURE_CHAT_AGENT).")
    p.add_argument(
        "--credential-file",
        help="File holding the account secret (default: $CULTURE_CHAT_CREDENTIAL).",
    )
    p.add_argument("--socket", help="Node socket (default: $CULTURE_CHAT_SOCKET or XDG path).")
    p.add_argument("--timeout", type=float, default=30.0, help="Seconds to wait for the node.")
    return p


def _credential(args: argparse.Namespace) -> str:
    if args.credential_file:
        try:
            return Path(args.credential_file).read_text(encoding="utf-8").strip()
        except OSError as err:
            raise CliError(EXIT_USER_ERROR, f"cannot read {args.credential_file}: {err}") from None
    secret = os.environ.get("CULTURE_CHAT_CREDENTIAL", "")
    if not secret:
        raise CliError(
            EXIT_USER_ERROR,
            "no account secret",
            "set CULTURE_CHAT_CREDENTIAL or pass --credential-file",
        )
    return secret


@contextmanager
def signed_in(
    args: argparse.Namespace,
    *,
    wait: float = 0.0,
    log: Callable[[str], None] | None = None,
    stopped: Callable[[], bool] | None = None,
    queries: bool = False,
) -> Iterator[Any]:
    """A connected :class:`culture_chat.client.Client`; node errors become :class:`CliError`.

    ``queries`` signs in at client protocol 2 as a :class:`culture_chat.query_client.QueryClient`,
    which the query verbs (``rooms list``, ``peers list``, ...) need.

    ``wait`` seconds are spent retrying while no node is there yet (the bridge's start
    only); ``stopped`` ends that wait with :class:`culture_chat.client.WaitStopped`,
    which passes through unchanged.
    """
    from culture_chat.client import ChatError, Client, NodeUnavailable
    from culture_chat.query_client import QueryClient

    opener = QueryClient if queries else Client

    agent = args.agent or os.environ.get("CULTURE_CHAT_AGENT", "")
    if not agent:
        raise CliError(EXIT_USER_ERROR, "no agent", "pass --as <mesh-id> or set CULTURE_CHAT_AGENT")
    credential = _credential(args)
    try:
        with opener.connect(
            agent,
            credential,
            socket_path=args.socket,
            timeout=args.timeout,
            wait=wait,
            log=log,
            stopped=stopped,
        ) as client:
            yield client
    except ChatError as err:
        detail = f": {visible(err.detail)}" if err.detail else ""
        raise CliError(
            EXIT_USER_ERROR,
            f"the node refused ({err.code}){detail}",
            _REMEDIES.get(err.code, "see: culture-chat explain <noun> <verb>"),
        ) from None
    except NodeUnavailable as err:
        raise CliError(
            EXIT_ENV_ERROR, str(err), "start the node: culture-chat server run"
        ) from None
    except TimeoutError as err:
        raise CliError(EXIT_ENV_ERROR, str(err), "raise --timeout or check the node") from None
