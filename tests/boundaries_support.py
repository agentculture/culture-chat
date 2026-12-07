"""The import and process checks of ``tests/test_node_boundaries.py`` that name programs.

- The gateway clients (``culture_chat.embed.gateway``, ``culture_chat.compact.gateway``) are
  imported only inside the embed and compact packages and by the two CLI modules that start
  those programs (:data:`GATEWAY_USERS`).
- No module of the node's packages (:data:`NODE_PACKAGES`, :data:`NODE_MODULES`) imports
  anything from ``culture_chat.embed`` or ``culture_chat.compact``, except the pure modules the
  web program uses (:data:`WEB_PURE`, by name, in ``culture_chat/web/`` only).
- In those packages no ``subprocess`` or ``os`` call runs ``curl`` or ``wget``, and no
  ``__import__`` or ``importlib.import_module`` takes an argument that is not a constant, except
  the web program's route loader (``culture_chat/web/app.py``, :func:`_route_loader`).

Each check is a function of one module's path and syntax tree; imports are read with ``ast``.
"""

from __future__ import annotations

import ast
import re

GATEWAYS = ("culture_chat.embed.gateway", "culture_chat.compact.gateway")
PROGRAMS = ("culture_chat.embed", "culture_chat.compact")
GATEWAY_USERS = frozenset(
    {"culture_chat/cli/_commands/embed.py", "culture_chat/cli/_commands/compact.py"}
)
PROGRAM_HOMES = ("culture_chat/embed/", "culture_chat/compact/")
NODE_PACKAGES = tuple(
    f"culture_chat/{name}/"
    for name in (
        "server", "store", "federation", "bridge", "protocol", "web", "db", "observe", "service",
        "explain",
    )
)  # fmt: skip
NODE_MODULES = frozenset(
    {"culture_chat/client.py", "culture_chat/query_client.py", "culture_chat/aio_client.py"}
)
#: What the web program imports of the compact and embed programs: their pure modules (standard
#: library only, no client of anything), by name. ``culture_chat.embed.config`` gives the drawing
#: the configured embedding model (``web/vectors.py``); ``compact.config`` already imports it.
WEB_PURE = (
    "culture_chat.compact.load",
    "culture_chat.compact.asks",
    "culture_chat.compact.config",
    "culture_chat.embed.config",
)
WEB_HOME = "culture_chat/web/"
TOOLS = re.compile(r"(^|/)(curl|wget)(\s|$)")
RUNNERS = frozenset({"run", "Popen", "call", "check_call", "check_output", "system", "popen"})
LOADERS = frozenset({"__import__", "import_module"})


def _under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def full_imports(path: str, tree: ast.AST) -> list[str]:
    """Every name an import brings in, as its full dotted path (``from a.b import c`` is
    ``a.b.c``; a relative import is resolved against ``path``); constant dynamic imports too."""
    package = path.removesuffix(".py").split("/")[:-1]
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package[: len(package) - node.level + 1]
                base = ".".join([*parts, base] if base else parts)
            names += [f"{base}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Call) and _loader(node) and _constant(node):
            names.append(str(node.args[0].value))  # type: ignore[attr-defined]
    return names


def _loader(node: ast.Call) -> bool:
    func = node.func
    return (func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")) in LOADERS


def _constant(node: ast.Call) -> bool:
    return bool(node.args) and isinstance(node.args[0], ast.Constant)


def is_node_module(path: str) -> bool:
    return path.startswith(NODE_PACKAGES) or path in NODE_MODULES


def gateway_import_faults(path: str, tree: ast.AST) -> list[str]:
    if path.startswith(PROGRAM_HOMES) or path in GATEWAY_USERS:
        return []
    return [
        f"imports {name}"
        for name in full_imports(path, tree)
        if any(_under(name, gateway) for gateway in GATEWAYS)
    ]


def program_import_faults(path: str, tree: ast.AST) -> list[str]:
    if not is_node_module(path):
        return []
    hits = []
    for name in full_imports(path, tree):
        pure = path.startswith(WEB_HOME) and any(_under(name, p) for p in WEB_PURE)
        if not pure and any(_under(name, program) for program in PROGRAMS):
            hits.append(f"imports {name}")
    return hits


def _route_loader(node: ast.Call) -> bool:
    """The web program's ``importlib.import_module(f"{routes.__name__}.{info.name}")``: it
    loads a module of its own ``routes`` package only."""
    arg = node.args[0] if node.args else None
    if not isinstance(arg, ast.JoinedStr) or not arg.values:
        return False
    first = arg.values[0]
    value = getattr(first, "value", None)
    return (
        isinstance(first, ast.FormattedValue)
        and isinstance(value, ast.Attribute)
        and value.attr == "__name__"
        and isinstance(value.value, ast.Name)
        and value.value.id == "routes"
    )


def process_faults(path: str, tree: ast.AST) -> list[str]:
    """``curl`` or ``wget`` run as a process, and a dynamic import of a name not constant."""
    if not is_node_module(path):
        return []
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    return [hit for node in calls if (hit := _call_fault(path, node))]


def _call_fault(path: str, node: ast.Call) -> str:
    if _loader(node):
        allowed = _constant(node) or (path == "culture_chat/web/app.py" and _route_loader(node))
        return "" if allowed else "imports a module named at run time"
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return "runs curl or wget" if name in RUNNERS and _names_tool(node) else ""


def _names_tool(node: ast.Call) -> bool:
    texts = [
        n.value
        for arg in node.args
        for n in ast.walk(arg)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    return any(TOOLS.search(text) for text in texts)


def program_faults(path: str, tree: ast.AST) -> list[str]:
    """Every fault of this module: the three checks above."""
    return (
        gateway_import_faults(path, tree)
        + program_import_faults(path, tree)
        + process_faults(path, tree)
    )
