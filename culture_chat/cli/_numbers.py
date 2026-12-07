"""Argparse types for the CLI's numeric flags: a bad value is a usage error that names the flag.

Each type raises :class:`argparse.ArgumentTypeError`, which argparse reports as
``argument --flag: <what it takes>, not '<value>'`` through the CLI's parser (exit 1, the
structured error, in text and in ``--json``), never as a program bug and never later, when
the value reaches a socket or the node.
"""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable

#: The most seconds a client verb waits for the node (``--timeout``): one week.
MAX_TIMEOUT = 604800.0
#: The highest position of a node's log (``position`` in the contract's ``common.json``).
MAX_POSITION = 9007199254740991


def seconds(*, low: float, high: float, low_open: bool = False) -> Callable[[str], float]:
    """A finite number of seconds from ``low`` (excluded with ``low_open``) to ``high``."""
    span = f"above {low:g} and at most {high:g}" if low_open else f"from {low:g} to {high:g}"

    def parse(text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            value = math.nan
        above = value > low if low_open else value >= low
        if not (math.isfinite(value) and above and value <= high):
            raise argparse.ArgumentTypeError(f"takes seconds {span}, not {text!r}")
        return value

    return parse


def whole(*, low: int, high: int = MAX_POSITION) -> Callable[[str], int]:
    """A whole number from ``low`` to ``high``."""

    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            value = low - 1
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(
                f"takes a whole number from {low} to {high}, not {text!r}"
            )
        return value

    return parse


#: ``--timeout`` of every client verb: more than 0 seconds, at most a week.
timeout = seconds(low=0, high=MAX_TIMEOUT, low_open=True)
