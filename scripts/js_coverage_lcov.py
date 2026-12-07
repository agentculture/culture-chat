#!/usr/bin/env python3
"""Turn the browser tests' captures (``tests/js_coverage.py``) into one lcov file.

    python3 scripts/js_coverage_lcov.py <captures directory> <lcov file>

A line of a script counts when it holds code (not blank, not a comment, not only closing
brackets). It is covered when any capture ran any character of its code. A script no capture
loaded is left out of the file, so the analysis counts it as not covered at all. Exit 0 always
when the arguments are right: an empty directory writes an empty file and says so.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

STATIC = Path("culture_chat/web/static")
NOT_CODE = re.compile(r"^\s*(//.*|[\s})\];,]*)$")


def _counts(length: int, ranges: list[list[int]]) -> list[int]:
    """Per character, the count of the smallest range that holds it (inner ranges win)."""
    counts = [0] * length
    for start, end, count in sorted(ranges, key=lambda r: (r[0], -r[1])):
        counts[start:end] = [count] * (min(end, length) - min(start, length))
    return counts


def covered_lines(source: str, ranges: list[list[int]]) -> set[int]:
    """The 1-based numbers of the code lines ``ranges`` ran."""
    counts = _counts(len(source), ranges)
    hit: set[int] = set()
    offset = 0
    for number, line in enumerate(source.split("\n"), start=1):
        ran = any(counts[offset + i] for i, ch in enumerate(line) if not ch.isspace())
        if ran and not NOT_CODE.match(line):
            hit.add(number)
        offset += len(line) + 1
    return hit


def code_lines(source: str) -> list[int]:
    return [n for n, line in enumerate(source.split("\n"), start=1) if not NOT_CODE.match(line)]


def lcov(captures: Path, root: Path = Path(".")) -> tuple[str, dict[str, tuple[int, int]]]:
    """The lcov text and, per script, how many code lines ran of how many."""
    hits: dict[str, set[int]] = {}
    for capture in sorted(captures.glob("*.json")) if captures.is_dir() else []:
        for name, ranges in json.loads(capture.read_text(encoding="utf-8")).items():
            path = root / STATIC / name
            if path.is_file():
                source = path.read_text(encoding="utf-8")
                hits.setdefault(name, set()).update(covered_lines(source, ranges))
    records, totals = [], {}
    for name in sorted(hits):
        lines = code_lines((root / STATIC / name).read_text(encoding="utf-8"))
        ran = [n for n in lines if n in hits[name]]
        totals[name] = (len(ran), len(lines))
        body = "\n".join(f"DA:{n},{1 if n in hits[name] else 0}" for n in lines)
        records.append(
            f"SF:{(STATIC / name).as_posix()}\n{body}\nLF:{len(lines)}\nLH:{len(ran)}\n"
            "end_of_record\n"
        )
    return "".join(records), totals


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    text, totals = lcov(Path(argv[0]))
    Path(argv[1]).write_text(text, encoding="utf-8")
    if not totals:
        print(f"js coverage: no capture in {argv[0]}; {argv[1]} is empty")
    for name, (ran, lines) in totals.items():
        print(f"js coverage: {name}: {ran} of {lines} code lines ran")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
