"""The browser tests' script coverage: V8's ranges to covered lines, and the lcov file."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from tests import js_coverage

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "js_coverage_lcov.py"
SPEC = importlib.util.spec_from_file_location("js_coverage_lcov", SCRIPT)
lcov_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lcov_script)

SOURCE = "\n".join(
    [
        "// a comment",
        "const a = 1;",
        "function never() {",
        "  return a + 1;",
        "}",
        "",
        "export const b = a;",
    ]
)


def _ranges() -> list[list[int]]:
    """The whole script ran; the function ``never`` did not."""
    start = SOURCE.index("function never")
    end = SOURCE.index("}", start) + 1
    return [[0, len(SOURCE), 1], [start, end, 0]]


def test_an_inner_range_that_did_not_run_wins_over_the_script_that_did() -> None:
    assert lcov_script.covered_lines(SOURCE, _ranges()) == {2, 7}
    # a comment, a blank line and a closing bracket are not code lines
    assert lcov_script.code_lines(SOURCE) == [2, 3, 4, 7]


def test_captures_are_merged_into_one_record_per_script(tmp_path) -> None:
    static = tmp_path / lcov_script.STATIC / "js"
    static.mkdir(parents=True)
    (static / "one.js").write_text(SOURCE, encoding="utf-8")
    captures = tmp_path / "captures"
    captures.mkdir()
    (captures / "a.json").write_text(json.dumps({"js/one.js": _ranges()}), encoding="utf-8")
    ran_all = [[0, len(SOURCE), 1]]
    (captures / "b.json").write_text(
        json.dumps({"js/one.js": ran_all, "js/gone.js": ran_all}), encoding="utf-8"
    )
    text, totals = lcov_script.lcov(captures, tmp_path)
    assert totals == {"js/one.js": (4, 4)}  # the second capture ran the function too
    assert text.startswith("SF:culture_chat/web/static/js/one.js\nDA:2,1\nDA:3,1\nDA:4,1\nDA:7,1\n")
    assert text.endswith("LF:4\nLH:4\nend_of_record\n")


def test_no_capture_writes_an_empty_file(tmp_path, capsys) -> None:
    out = tmp_path / "js-lcov.info"
    assert lcov_script.main([str(tmp_path / "absent"), str(out)]) == 0
    assert out.read_text(encoding="utf-8") == ""
    assert "no capture" in capsys.readouterr().out
    assert lcov_script.main([]) == 2


def test_only_the_programs_own_scripts_are_kept() -> None:
    function = {"ranges": [{"startOffset": 0, "endOffset": 9, "count": 1}]}
    result = [
        {"url": "https://chat.example/static/abc123/js/live.js", "functions": [function]},
        {"url": "https://chat.example/static/abc123/vendor/embeddings-tumbler.js", "functions": []},
        {"url": "", "functions": [function]},
    ]
    assert js_coverage.ranges_by_script(result) == {"js/live.js": [[0, 9, 1]]}


def test_nothing_is_recorded_unless_asked(monkeypatch, tmp_path) -> None:
    class Recorder:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def call(self, method: str, params: dict | None = None) -> dict:
            self.calls.append(method)
            function = {"ranges": [{"startOffset": 0, "endOffset": 4, "count": 1}]}
            return {"result": [{"url": "/static/v/js/main.js", "functions": [function]}]}

    off = Recorder()
    monkeypatch.delenv(js_coverage.ENV, raising=False)
    js_coverage.start(off)
    js_coverage.take(off)
    assert off.calls == []
    on = Recorder()
    monkeypatch.setenv(js_coverage.ENV, str(tmp_path / "captures"))
    js_coverage.start(on)
    js_coverage.take(on)
    assert on.calls == [
        "Profiler.enable",
        "Profiler.startPreciseCoverage",
        "Profiler.takePreciseCoverage",
    ]
    written = list((tmp_path / "captures").glob("*.json"))
    assert len(written) == 1
    assert json.loads(written[0].read_text(encoding="utf-8")) == {"js/main.js": [[0, 4, 1]]}


def test_a_block_comment_is_not_a_code_line() -> None:
    source = "/* one\n * two\n */\nconst a = 1; /* after code */\n/* alone */\n"
    assert lcov_script.code_lines(source) == [4]
    assert lcov_script.covered_lines(source, [[0, len(source), 1]]) == {4}


def test_places_are_counted_in_utf16_units() -> None:
    """A character outside the basic plane is two units for V8: the range of the second line
    starts one unit later than its place in Python's text."""
    source = 'const a = "\U0001f600";\nconst b = 2;'
    start = source.index("const b") + 1
    assert lcov_script.covered_lines(source, [[start, start + len("const b = 2;"), 1]]) == {2}
    assert lcov_script.covered_lines(source, [[0, start - 1, 1]]) == {1}


class _Gone:
    def call(self, method: str, params: dict | None = None) -> dict:
        raise RuntimeError("the browser closed its pipe")


def test_a_browser_that_cannot_answer_is_warned_about(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(js_coverage.ENV, str(tmp_path))
    gone = _Gone()
    with pytest.warns(RuntimeWarning, match="no script coverage was captured"):
        js_coverage.take(gone)
    assert list(tmp_path.iterdir()) == []
