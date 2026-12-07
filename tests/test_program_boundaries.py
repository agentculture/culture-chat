"""The gateway, program-import and process checks, each shown to fail on a planted violation
(review finding: ``from culture_chat.embed.gateway import Gateway`` planted in a node module was
flagged by neither static check). The checks are in ``tests/boundaries_support.py`` and run inside
``http_client_faults`` (``tests/test_node_boundaries.py``)."""

from __future__ import annotations

import pytest

from tests.boundaries_support import GATEWAY_USERS, NODE_MODULES, NODE_PACKAGES, WEB_PURE
from tests.test_node_boundaries import (
    SERVER_NODE,
    WEB_APP,
    http_client_faults,
    package_sources,
    with_line,
)

RUNS = "runs curl or wget"
NODE_SAMPLES = [f"{package}__init__.py" for package in NODE_PACKAGES] + sorted(NODE_MODULES)


def _faults(path: str, line: str) -> dict[str, list[str]]:
    return http_client_faults(package_sources(with_line(path, line)))


@pytest.mark.parametrize(
    "line",
    [
        "from culture_chat.embed.gateway import Gateway",
        "from culture_chat.compact.gateway import ChatGateway",
        "import culture_chat.embed.gateway",
        "from culture_chat.embed import gateway",
        "import importlib\ng = importlib.import_module('culture_chat.compact.gateway')",
    ],
)
def test_a_gateway_import_outside_its_programs_is_found(line: str) -> None:
    for path in (SERVER_NODE, "culture_chat/cli/_commands/rooms.py", "culture_chat/paths.py"):
        found = _faults(path, line)
        assert list(found) == [path], (path, line)
        assert any("gateway" in hit for hit in found[path]), (path, line)


def test_the_gateway_may_be_imported_by_its_programs_and_their_cli_modules() -> None:
    line = "from culture_chat.embed.gateway import GatewayError"
    for path in ("culture_chat/compact/main.py", "culture_chat/embed/follow.py", *GATEWAY_USERS):
        assert _faults(path, line) == {}, path


@pytest.mark.parametrize("path", NODE_SAMPLES)
@pytest.mark.parametrize(
    "line",
    [
        "from culture_chat.embed.main import Embedder",
        "from culture_chat.compact import main",
        "import culture_chat.compact.stretch",
        "from culture_chat import embed",
        "from culture_chat.embed.vectors import Vectors",
    ],
)
def test_a_node_module_importing_the_embed_or_compact_program_is_found(path, line) -> None:
    found = _faults(path, line)
    assert list(found) == [path], line
    assert any(hit.startswith("imports culture_chat.") for hit in found[path]), line


def test_a_relative_import_of_a_program_is_found() -> None:
    found = _faults("culture_chat/server/node.py", "from ..compact import main")
    assert found == {SERVER_NODE: ["imports culture_chat.compact.main"]}


def test_the_web_program_may_import_the_four_pure_modules_by_name_only() -> None:
    assert WEB_PURE == (
        "culture_chat.compact.load",
        "culture_chat.compact.asks",
        "culture_chat.compact.config",
        "culture_chat.embed.config",
    )
    for line in (
        "from culture_chat.compact.load import Budget",
        "from culture_chat.compact import asks",
        "from culture_chat.compact.config import budgets",
        "from culture_chat.embed.config import model_of",
    ):
        assert _faults(WEB_APP, line) == {}, line
        assert list(_faults(SERVER_NODE, line)) == [SERVER_NODE], line  # the web program only
    assert list(_faults(WEB_APP, "from culture_chat.compact import stretch")) == [WEB_APP]
    assert list(_faults(WEB_APP, "from culture_chat.embed import vectors")) == [WEB_APP]


@pytest.mark.parametrize(
    ("line", "hit"),
    [
        ("import xmlrpc.client", "xmlrpc.client"),
        ("from xmlrpc import client", "xmlrpc.client"),
        ("import websockets", "websockets"),
        ("import grpc", "grpc"),
        (
            "import subprocess\nsubprocess.run(['curl', 'http://127.0.0.1:4000/v1/x'])",
            RUNS,
        ),
        ("import subprocess\nsubprocess.Popen(['/usr/bin/wget', '-q', 'x'])", RUNS),
        ("import os\nos.system('curl -s x')", RUNS),
        ("m = __import__('http' + '.client')", "imports a module named at run time"),
        (
            "import importlib\nname = 'ht' + 'tpx'\nm = importlib.import_module(name)",
            "imports a module named at run time",
        ),
    ],
)
def test_other_network_clients_and_run_time_imports_are_found(line: str, hit: str) -> None:
    for path in (SERVER_NODE, WEB_APP, "culture_chat/observe/report.py", "culture_chat/client.py"):
        found = _faults(path, line)
        assert list(found) == [path], (path, line)
        assert hit in found[path], (path, line)


def test_the_web_route_loader_is_the_one_run_time_import_allowed() -> None:
    assert http_client_faults(package_sources()) == {}
    other = "import importlib\nm = importlib.import_module(f'{other.__name__}.x')"
    assert list(_faults(WEB_APP, other)) == [WEB_APP]
    same = "import importlib\nm = importlib.import_module(f'{routes.__name__}.x')"
    assert list(_faults(SERVER_NODE, same)) == [SERVER_NODE]  # in the web program only
