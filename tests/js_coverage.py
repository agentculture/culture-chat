"""Which lines of the page's own scripts the browser tests ran.

Off unless ``CULTURE_CHAT_JS_COVERAGE`` names a directory (CI sets it). Then the test browser
records V8's block coverage, and each capture is written there as one JSON file: for every script
of ``culture_chat/web/static/js`` the page loaded, the ranges V8 reported.
``scripts/js_coverage_lcov.py`` turns the directory into one lcov file. A capture is taken before
every navigation the test makes and when the browser closes; what ran before a navigation the
page made by itself (a plain form, a reload) is not captured.
"""

from __future__ import annotations

import json
import os
import re
import uuid
import warnings
from pathlib import Path
from typing import Any

ENV = "CULTURE_CHAT_JS_COVERAGE"
#: The address of one of the program's own scripts; the vendored one is not ours to measure.
OWN_SCRIPT = re.compile(r"/static/[^/]+/(js/[A-Za-z0-9_.-]+\.js)$")


def directory() -> Path | None:
    value = os.environ.get(ENV, "")
    return Path(value) if value else None


def start(browser: Any) -> None:
    """Begin recording in ``browser`` (a ``tests.browser_support.Browser``), when asked to."""
    if directory() is None:
        return
    browser.call("Profiler.enable")
    browser.call("Profiler.startPreciseCoverage", {"callCount": False, "detailed": True})


def ranges_by_script(result: list[dict[str, Any]]) -> dict[str, list[list[int]]]:
    """V8's answer, kept for the program's own scripts: name to ``[start, end, count]`` lists."""
    found: dict[str, list[list[int]]] = {}
    for script in result:
        match = OWN_SCRIPT.search(script.get("url", "").split("?")[0])
        if not match:
            continue
        ranges = found.setdefault(match.group(1), [])
        for function in script.get("functions", []):
            for r in function.get("ranges", []):
                ranges.append([r["startOffset"], r["endOffset"], r["count"]])
    return found


def take(browser: Any) -> None:
    """Write what ran since the last capture. A browser that cannot answer fails no test, but
    it is warned about: a missing capture must not pass for a script that did not run."""
    target = directory()
    if target is None:
        return
    try:
        result = browser.call("Profiler.takePreciseCoverage")["result"]
    except Exception as err:  # noqa: BLE001 - also raised by a browser that is already gone
        warnings.warn(f"no script coverage was captured: {err}", RuntimeWarning, stacklevel=2)
        return
    found = ranges_by_script(result)
    if found:
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{uuid.uuid4().hex}.json").write_text(json.dumps(found), encoding="utf-8")
