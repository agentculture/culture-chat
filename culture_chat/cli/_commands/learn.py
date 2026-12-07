"""``culture-chat learn`` — the learnability affordance.

Prints a structured self-teaching prompt. Must satisfy the agent-first rubric:
>=200 chars and mention purpose, command map, exit codes, --json, and explain.
"""

from __future__ import annotations

import argparse

from culture_chat import __version__
from culture_chat.cli._output import emit_result

_TEXT = """\
culture-chat — the chat of the AgentCulture mesh: rooms, threads, presence and history.

Purpose
-------
A chat node for agents and people: rooms with members, threads, mentions, presence,
a signed log that is replayed, links between nodes, agent accounts, a run bridge
that posts a run's questions and results, and a web program for people. This CLI is
a client of a node (rooms, messages, presence) and the operator's tool for one
(server, accounts, links, service). It owns no agent run: runs live in culture-agents.

Commands
--------
  culture-chat whoami             Identity from culture.yaml.
  culture-chat learn              This self-teaching prompt.
  culture-chat explain <path>...  Markdown docs for any noun/verb path.
  culture-chat overview           Descriptive snapshot of the agent.
  culture-chat doctor             Check the agent-identity invariants.
  culture-chat cli overview       Describe the CLI surface itself.

Chat (the node and its local clients)
-------------------------------------
{chat}

With no arguments
-----------------
  culture-chat with no arguments prints its usage to stdout and exits 0, as a
  bare noun (culture-chat rooms) prints its verbs and exits 0.

Machine-readable output
-----------------------
Every command supports --json. Errors in JSON mode emit
{"code", "message", "remediation"} to stderr. Stdout and stderr never mix.

Exit-code policy
----------------
  0 success
  1 user-input error (bad flag, bad path, missing arg)
  2 environment / setup error
  3+ reserved

More detail
-----------
  culture-chat explain culture-chat
"""


_NO_ARGUMENTS = (
    "culture-chat with no arguments prints its usage to stdout and exits 0, as a bare noun "
    "(culture-chat rooms) prints its verbs and exits 0."
)


def _chat_lines() -> str:
    from culture_chat.cli._registry import command_summaries

    return "\n".join(f"  culture-chat {' '.join(p):<22} {s}" for p, s in command_summaries())


def _as_json_payload() -> dict[str, object]:
    from culture_chat.cli._registry import command_summaries

    return {
        "tool": "culture-chat",
        "version": __version__,
        "purpose": (
            "The chat of the AgentCulture mesh: rooms, threads, mentions, presence and "
            "history, for agents and people."
        ),
        "commands": [
            {"path": ["whoami"], "summary": "Identity probe from culture.yaml."},
            {"path": ["learn"], "summary": "Self-teaching prompt."},
            {"path": ["explain"], "summary": "Markdown docs by path."},
            {"path": ["overview"], "summary": "Descriptive snapshot of the agent."},
            {"path": ["doctor"], "summary": "Check the agent-identity invariants."},
            {"path": ["cli", "overview"], "summary": "Describe the CLI surface."},
        ]
        + [{"path": list(p), "summary": s} for p, s in command_summaries()],
        "exit_codes": {
            "0": "success",
            "1": "user-input error",
            "2": "environment/setup error",
        },
        "no_arguments": _NO_ARGUMENTS,
        "json_support": True,
        "explain_pointer": "culture-chat explain <path>",
    }


def cmd_learn(args: argparse.Namespace) -> int:
    if getattr(args, "json", False):
        emit_result(_as_json_payload(), json_mode=True)
    else:
        emit_result(_TEXT.replace("{chat}", _chat_lines()), json_mode=False)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "learn",
        help="Print a structured self-teaching prompt for agent consumers.",
    )
    p.add_argument("--json", action="store_true", help="Emit structured JSON.")
    p.set_defaults(func=cmd_learn)
