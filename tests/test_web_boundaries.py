"""The web program is its own package: nothing of the node, no TCP listener, no HTTP client.

Design record Decision 2: ``culture_chat/web/`` imports nothing from the node (``server``,
``federation``, ``store``, ``bridge``), so it can be moved out later, and it speaks only the
client protocol. Each check runs on the real package, where it must find nothing, and on a
planted sample, where it must find the fault.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WEB = REPO / "culture_chat" / "web"
#: What the web program and its node client must never load, directly or through another module.
NODE_PACKAGES = ("server", "federation", "store", "bridge")
WEB_MODULES = ("culture_chat.web", "culture_chat.aio_client")


def node_imports(source: str, module: str = "culture_chat.web.x") -> list[str]:
    """The node modules a source file imports by name (relative imports resolved)."""
    found = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = module.split(".")[: -node.level]
                base = ".".join(parts + ([base] if base else []))
            names = [base] + [f"{base}.{a.name}" for a in node.names]
        for name in names:
            parts = name.split(".")
            if len(parts) > 1 and parts[0] == "culture_chat" and parts[1] in NODE_PACKAGES:
                found.append(name)
    return found


def _module_name(path: Path) -> str:
    rel = path.relative_to(REPO).with_suffix("")
    return ".".join(rel.parts)


def test_no_web_module_imports_the_node() -> None:
    files = sorted(WEB.rglob("*.py")) + [REPO / "culture_chat" / "aio_client.py"]
    assert len(files) > 5
    found = {}
    for path in files:
        faults = node_imports(path.read_text("utf-8"), _module_name(path))
        if faults:
            found[str(path.relative_to(REPO))] = faults
    assert found == {}


def test_the_import_check_finds_a_planted_node_import() -> None:
    planted = "from culture_chat.server import node\nfrom ..store.ids import x\nimport os\n"
    assert node_imports(planted, "culture_chat.web.routes") == [
        "culture_chat.server",
        "culture_chat.server.node",
        "culture_chat.store.ids",
        "culture_chat.store.ids.x",
    ]


_PROBE = """
import importlib, pkgutil, sys
for name in {modules}:
    module = importlib.import_module(name)
    for info in pkgutil.walk_packages(getattr(module, "__path__", []), name + "."):
        importlib.import_module(info.name)
print(" ".join(sorted(m for m in sys.modules
    if m.split(".")[:2][0] == "culture_chat" and len(m.split(".")) > 1
    and m.split(".")[1] in {packages})))
"""


def loaded_node_modules(modules: tuple[str, ...]) -> set[str]:
    """Import every module of ``modules`` in a fresh interpreter; the node modules it loaded."""
    code = _PROBE.replace("{modules}", repr(modules)).replace("{packages}", repr(NODE_PACKAGES))
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    return set(done.stdout.split())


def test_the_web_package_loads_no_node_module_in_a_fresh_process() -> None:
    assert loaded_node_modules(WEB_MODULES) == set()


def test_the_fresh_process_check_sees_a_planted_node_import() -> None:
    assert "culture_chat.store.ids" in loaded_node_modules(("culture_chat.client",))


# -- no TCP listener, no HTTP client ---------------------------------------------------

LISTEN_CALLS = {"start_server", "create_server", "bind", "listen"}
INET = {"AF_INET", "AF_INET6"}
#: HTTP servers and clients of the standard library (and the usual third-party ones): the web
#: program writes its own small server and needs no client. ``http.HTTPStatus`` is allowed.
WEB_LIBS = {"http", "urllib", "urllib3", "socketserver", "requests", "httpx", "aiohttp"}


def network_faults(source: str) -> list[str]:
    """TCP-shaped code: an inet address family, or a listener made other than on a Unix path."""
    faults = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in INET:
            faults.append(f"uses {node.attr}")
        if isinstance(node, ast.Name) and node.id in INET:
            faults.append(f"uses {node.id}")
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in LISTEN_CALLS:
                faults.append(f"calls {name}")
        if isinstance(node, ast.Import):
            faults += [f"imports {a.name}" for a in node.names if a.name.split(".")[0] in WEB_LIBS]
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in WEB_LIBS:
            only_status = node.module == "http" and all(a.name == "HTTPStatus" for a in node.names)
            if not only_status:
                faults.append(f"imports {node.module}")
    return faults


def test_the_web_package_has_no_tcp_listener_and_no_http_library() -> None:
    files = sorted(WEB.rglob("*.py")) + [REPO / "culture_chat" / "aio_client.py"]
    found = {}
    for path in files:
        faults = network_faults(path.read_text("utf-8"))
        if faults:
            found[str(path.relative_to(REPO))] = faults
    assert found == {}


def test_the_network_check_finds_planted_listeners() -> None:
    planted = (
        "import asyncio, socket\nfrom http.server import HTTPServer\n"
        "s = socket.socket(socket.AF_INET)\n"
        "asyncio.start_server(h, '127.0.0.1', 8080)\n"
        "srv.bind(('0.0.0.0', 80))\n"
    )
    faults = network_faults(planted)
    assert "uses AF_INET" in faults
    assert "calls start_server" in faults
    assert "calls bind" in faults
    assert any(f.startswith("imports") for f in faults)


def test_the_web_package_loads_no_gateway_client_in_a_fresh_process() -> None:
    """The page reads the compact program's budgets and writes its asks (``compact.load``,
    ``compact.asks``, ``compact.config``) and never loads a module that calls the gateway."""
    code = (
        "import importlib, pkgutil, sys\n"
        "import culture_chat.web as w\n"
        "for i in pkgutil.walk_packages(w.__path__, 'culture_chat.web.'):\n"
        "    importlib.import_module(i.name)\n"
        "print(' '.join(sorted(m for m in sys.modules if m.endswith('.gateway')"
        " or m == 'http.client')))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert "culture_chat.compact.load" not in done.stdout  # the check names only gateways
    assert done.stdout.split() == []
