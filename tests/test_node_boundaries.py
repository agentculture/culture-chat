"""The node's boundaries, proved to fail on a violation (spec claims c34 and c36, honesty h32).

- no module imports an HTTP client (or XML-RPC, WebSocket, gRPC), except the two gateway modules
  of the embed and compact programs, by name (``tests.test_boundaries.HTTP_ALLOWED``); the
  gateways are imported only by their programs, the node imports nothing of either program but
  the web program's pure modules, and no node module runs ``curl`` or ``wget`` or imports a
  module named at run time (``tests/boundaries_support.py``);
- no module but the two gateway modules names a model endpoint, and none imports an AI SDK;
- no code path connects to the IRC server or irc-lens: no IRC library, no IRC port, no address
  of irc-lens; the people import reads a local copy of irc-lens' SQLite file only, in
  ``culture_chat/db/irclens_source.py``.

Each check is a function of a ``{module path: source}`` map, run on the real package, where it
must find nothing, and on the real package with a planted fault, where it must name the module.
Imports are read with ``ast``, never searched as text.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys

from tests.boundaries_support import program_faults
from tests.test_boundaries import (
    HTTP_ALLOWED,
    HTTP_CLIENTS,
    IRC_MODULES,
    IRC_PORTS,
    MODEL_CLIENTS,
    MODEL_PREFIXES,
    PACKAGE,
    REPO,
    _norm,
)

SERVER_NODE = "culture_chat/server/node.py"
WEB_APP = "culture_chat/web/app.py"
EMBED_MAIN = "culture_chat/embed/main.py"
EMBED_GATEWAY = "culture_chat/embed/gateway.py"
COMPACT_GATEWAY = "culture_chat/compact/gateway.py"
IRC_SOURCE = "culture_chat/db/irclens_source.py"
#: The modules that may import the irc-lens copy's reader: the import and its CLI verbs.
IRC_SOURCE_USERS = frozenset(
    {"culture_chat/db/people_import.py", "culture_chat/cli/_commands/people.py"}
)
#: The only modules that may name a model endpoint: the two gateway clients.
MODEL_HOMES = frozenset({"culture_chat/embed/gateway.py", "culture_chat/compact/gateway.py"})
MODEL_ENDPOINT = re.compile(
    r"/v1/(?:chat/completions|completions|embeddings|responses|messages)"
    r"|api\.openai\.com|api\.anthropic\.com|generativelanguage\.googleapis"
)
IRC_STRING_PORT = re.compile(r"(?:^|[^0-9])(?:6667|6697)(?![0-9])")
IRC_SCHEME = re.compile(r"^ircs?://")
LENS_NAME = re.compile(r"irc-?lens", re.IGNORECASE)
LENS_PORT = re.compile(r":[0-9]{2,5}(?![0-9])")
LENS_PACKAGE = re.compile(r"^irc[_-]?lens(\.|$)")
IMPORTS = "imports "
DYNAMIC_IMPORTS = {"__import__", "import_module"}


def package_sources(planted: dict[str, str] | None = None) -> dict[str, str]:
    """Every module of the package, by path, with ``planted`` modules added or replaced."""
    found = {
        path.relative_to(REPO).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE.rglob("*.py"))
    }
    return {**found, **(planted or {})}


def with_line(path: str, line: str) -> dict[str, str]:
    """A copy of the real module ``path`` with ``line`` added at its end (an unsaved fault)."""
    return {path: package_sources().get(path, "") + "\n" + line + "\n"}


def imported_names(tree: ast.AST) -> list[str]:
    """Every module an import names, and each name imported from it (``from http import client``
    is ``http`` and ``http.client``)."""
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names += [node.module] + [f"{node.module}.{a.name}" for a in node.names]
    return names


def dynamic_imports(tree: ast.AST) -> list[str]:
    """The module a constant names in ``importlib.import_module(...)`` or ``__import__(...)``."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        first = node.args[0] if node.args else None
        if name in DYNAMIC_IMPORTS and isinstance(first, ast.Constant):
            found.append(str(first.value))
    return found


def strings(tree: ast.AST) -> list[str]:
    return [
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


# -- no HTTP client, but the two gateways by name ----------------------------------------


def http_client_faults(sources: dict[str, str]) -> dict[str, list[str]]:
    """Network clients outside the two gateways, and the program checks of
    ``tests/boundaries_support.py`` (a gateway imported where it may not be, the embed or compact
    program imported into the node, ``curl`` or ``wget`` run, a module named at run time)."""
    found = {}
    for path, source in sources.items():
        tree = ast.parse(source)
        hits = set(program_faults(path, tree))
        if path not in HTTP_ALLOWED:
            names = imported_names(tree) + dynamic_imports(tree)
            hits |= {n for n in names if HTTP_CLIENTS.search(n)}
        if hits:
            found[path] = sorted(hits)
    return found


def test_no_module_imports_an_http_client_but_the_two_gateways() -> None:
    assert http_client_faults(package_sources()) == {}
    sources = package_sources()
    for path in HTTP_ALLOWED:  # the exception is used, by name
        assert any(HTTP_CLIENTS.search(n) for n in imported_names(ast.parse(sources[path])))


def test_the_http_check_fails_when_a_node_module_imports_an_http_client() -> None:
    for line, hit in (
        ("import http.client", "http.client"),
        ("from http import client", "http.client"),
        ("import urllib.request as r", "urllib.request"),
        ("from urllib.request import urlopen", "urllib.request"),
        ("import aiohttp", "aiohttp"),
        ("import importlib\nloaded = importlib.import_module('httpx')", "httpx"),
    ):
        for path in (SERVER_NODE, WEB_APP, EMBED_MAIN, "culture_chat/store/store.py"):
            found = http_client_faults(package_sources(with_line(path, line)))
            assert list(found) == [path], (path, line)
            assert hit in found[path], (path, line)


def test_the_http_check_lets_the_gateway_modules_alone_import_one() -> None:
    for path in (EMBED_GATEWAY, COMPACT_GATEWAY):
        assert http_client_faults(package_sources(with_line(path, "import http.client"))) == {}
    swapped = package_sources(with_line(EMBED_GATEWAY, "x = 1"))  # same name, other directory
    swapped["culture_chat/embed/other_gateway.py"] = "import http.client\n"
    assert list(http_client_faults(swapped)) == ["culture_chat/embed/other_gateway.py"]


def test_no_node_module_loads_an_http_client_in_a_fresh_process() -> None:
    """The proof by running it: import every module of the node and its stores, then ask."""
    code = (
        "import importlib, pkgutil, sys\n"
        "import culture_chat.server, culture_chat.store, culture_chat.federation\n"
        "import culture_chat.bridge, culture_chat.protocol\n"
        "for pkg in (culture_chat.server, culture_chat.store, culture_chat.federation,\n"
        "            culture_chat.bridge, culture_chat.protocol):\n"
        "    for i in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + '.'):\n"
        "        importlib.import_module(i.name)\n"
        "bad = {'http.client', 'urllib.request', 'urllib3', 'requests', 'httpx', 'aiohttp'}\n"
        "print(' '.join(sorted(bad & set(sys.modules))))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == []


# -- no model call outside the two gateway modules --------------------------------


def _is_sdk(name: str) -> bool:
    top = _norm(name.split(".")[0])
    dotted = _norm(name)
    return any(c in MODEL_CLIENTS or c.startswith(MODEL_PREFIXES) for c in (top, dotted))


def model_faults(sources: dict[str, str]) -> dict[str, list[str]]:
    found = {}
    for path, source in sources.items():
        tree = ast.parse(source)
        hits = [f"{IMPORTS}{n}" for n in imported_names(tree) + dynamic_imports(tree) if _is_sdk(n)]
        if path not in MODEL_HOMES:
            hits += [
                f"names {m.group(0)}" for s in strings(tree) if (m := MODEL_ENDPOINT.search(s))
            ]
        if hits:
            found[path] = sorted(set(hits))
    return found


def test_no_module_calls_or_names_a_model_outside_the_two_gateway_modules() -> None:
    assert model_faults(package_sources()) == {}
    named = {
        path
        for path, source in package_sources().items()
        if any(MODEL_ENDPOINT.search(s) for s in strings(ast.parse(source)))
    }
    assert named == {EMBED_GATEWAY, COMPACT_GATEWAY}  # the endpoints are named, in those two only


def test_the_model_check_fails_on_an_endpoint_or_an_sdk_outside_the_gateways() -> None:
    for path in (SERVER_NODE, WEB_APP, "culture_chat/client.py"):
        endpoint = model_faults(package_sources(with_line(path, "URL = '/v1/chat/completions'")))
        assert endpoint == {path: ["names /v1/chat/completions"]}
        embed = model_faults(package_sources(with_line(path, "U = 'http://x/v1/embeddings'")))
        assert embed == {path: ["names /v1/embeddings"]}
        sdk = model_faults(package_sources(with_line(path, "import openai")))
        assert sdk == {path: [IMPORTS + "openai"]}
        library = model_faults(package_sources(with_line(path, "from anthropic import Anthropic")))
        assert library == {path: [IMPORTS + "anthropic", IMPORTS + "anthropic.Anthropic"]}
    inside = package_sources(with_line(EMBED_GATEWAY, "URL = '/v1/embeddings'"))
    assert model_faults(inside) == {}  # a name is allowed in the two gateway modules only
    for path in (EMBED_MAIN, "culture_chat/compact/load.py"):  # not elsewhere in the packages
        planted = "URL = 'https://api.openai.com/v1/chat/completions'"
        assert list(model_faults(package_sources(with_line(path, planted)))) == [path]
    assert model_faults(package_sources(with_line(EMBED_MAIN, "import openai"))) == {
        EMBED_MAIN: [IMPORTS + "openai"]  # an SDK is allowed nowhere
    }


# -- no connection to the IRC server or irc-lens -----------------------------------------


def irc_faults(path: str, source: str) -> list[str]:
    tree = ast.parse(source)
    hits = []
    for name in imported_names(tree) + dynamic_imports(tree):
        if IRC_MODULES.search(name) or LENS_PACKAGE.search(name):
            hits.append(f"{IMPORTS}{name}")
        if name.endswith("irclens_source") and path not in IRC_SOURCE_USERS | {IRC_SOURCE}:
            hits.append(f"{IMPORTS}{name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and node.value in IRC_PORTS:
            hits.append(f"names port {node.value}")
    for text in strings(tree):
        if IRC_STRING_PORT.search(text) or IRC_SCHEME.search(text):
            hits.append(f"names an IRC address {text[:30]!r}")
        if LENS_NAME.search(text) and ("://" in text or LENS_PORT.search(text)):
            hits.append(f"names an irc-lens address {text[:30]!r}")
    return hits


def all_irc_faults(sources: dict[str, str]) -> dict[str, list[str]]:
    found = {p: irc_faults(p, s) for p, s in sources.items()}
    return {p: hits for p, hits in found.items() if hits}


def test_no_code_path_connects_to_the_irc_server_or_irc_lens() -> None:
    assert all_irc_faults(package_sources()) == {}


def test_the_people_import_reads_a_local_copy_of_the_irc_lens_file_and_nothing_else() -> None:
    sources = package_sources()
    users = {
        path
        for path, source in sources.items()
        if any(n.endswith("irclens_source") for n in imported_names(ast.parse(source)))
    }
    assert users == IRC_SOURCE_USERS  # only the import and its verbs read it
    tree = ast.parse(sources[IRC_SOURCE])
    assert any("mode=ro" in s for s in strings(tree))  # opened read-only, a file path
    assert not any("://" in s and "file:" not in s for s in strings(tree))  # no network address


def test_the_irc_check_fails_on_each_way_to_reach_the_irc_server_or_irc_lens() -> None:
    planted = (
        ("import irc.client", IMPORTS + "irc.client"),
        ("import socket\nsocket.create_connection(('127.0.0.1', 6667))", "names port 6667"),
        ("PORT = 6697", "names port 6697"),
        ("ADDR = 'thor.example:6667'", "names an IRC address 'thor.example:6667'"),
        ("ADDR = 'ircs://thor.example'", "names an IRC address 'ircs://thor.example'"),
        ("URL = 'http://127.0.0.1:8765/irc-lens'", "names an irc-lens address"),
        ("BASE = 'irclens:8080'", "names an irc-lens address"),
        ("import irc_lens.app", IMPORTS + "irc_lens.app"),
        ("from culture_chat.db import irclens_source", IMPORTS + "culture_chat.db.irclens_source"),
    )
    for line, expected in planted:
        found = all_irc_faults(package_sources(with_line(SERVER_NODE, line)))
        assert list(found) == [SERVER_NODE], line
        assert any(h.startswith(expected) for h in found[SERVER_NODE]), line
    reader = {"culture_chat/db/people_import.py": "from culture_chat.db.irclens_source import X\n"}
    assert all_irc_faults(reader) == {}  # the import's own use of the reader is the one allowed
