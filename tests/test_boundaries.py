"""Acceptance: approved dependencies only, no model client, no IRC connection, no stray psycopg.

Each check is a function run twice: on the real package, where it must find
nothing, and on a planted sample, where it must find the fault (so a check that
silently finds nothing cannot pass).
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "culture_chat"

#: Model, embedding and LLM-framework clients (PyPI names, normalised).
MODEL_CLIENTS = frozenset(
    {
        "anthropic",
        "openai",
        "google-generativeai",
        "google-genai",
        "google-cloud-aiplatform",
        "vertexai",
        "cohere",
        "mistralai",
        "ollama",
        "litellm",
        "groq",
        "together",
        "replicate",
        "voyageai",
        "huggingface-hub",
        "transformers",
        "sentence-transformers",
        "tiktoken",
        "llama-index",
        "llama-cpp-python",
        "fastembed",
        "boto3",
        "ai21",
        "instructor",
    }
)
MODEL_PREFIXES = ("langchain", "llama-index-", "openai-", "anthropic-")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def model_clients_in(names: set[str]) -> set[str]:
    found = {_norm(n) for n in names}
    return {n for n in found if n in MODEL_CLIENTS or n.startswith(MODEL_PREFIXES)}


def runtime_closure(lock: dict, root: str = "culture-chat") -> set[str]:
    """Every package the root needs at run time, by walking ``uv.lock`` (dev groups excluded).

    A dependency asked for with extras (``psycopg[binary,pool]``) brings in the packages its
    ``optional-dependencies`` list under each of those extras.
    """
    packages = {_norm(p["name"]): p for p in lock["package"]}
    seen: set[str] = set()
    todo = [(_norm(root), ())]
    while todo:
        name, extras = todo.pop()
        package = packages.get(name, {})
        deps = list(package.get("dependencies", []))
        for extra in extras:
            deps += package.get("optional-dependencies", {}).get(extra, [])
        for dep in deps:
            dep_name, dep_extras = _norm(dep["name"]), tuple(dep.get("extra", ()))
            if (dep_name, dep_extras) not in seen:
                seen.add((dep_name, dep_extras))
                todo.append((dep_name, dep_extras))
    return {name for name, _ in seen}


def declared_dependencies(pyproject: dict) -> set[str]:
    deps = pyproject["project"].get("dependencies", [])
    return {_norm(re.split(r"[\s<>=!~;\[]", d, maxsplit=1)[0]) for d in deps}


#: The runtime dependencies the owner approved: ``cryptography`` on 2026-11-30 (the protocol),
#: ``psycopg`` with its ``binary`` and ``pool`` extras (psycopg-binary, psycopg-pool) on
#: 2026-12-02 (design record Decision 13). Any other is a third the owner has not approved.
APPROVED = frozenset({"cryptography", "psycopg"})
PSYCOPG_EXTRAS = frozenset({"binary", "pool"})


def unapproved(declared: set[str]) -> set[str]:
    return declared - APPROVED


def declared_extras(pyproject: dict, name: str) -> set[str]:
    for dep in pyproject["project"].get("dependencies", []):
        match = re.match(r"\s*([A-Za-z0-9_.-]+)\s*(?:\[([^\]]*)\])?", dep)
        if match and _norm(match.group(1)) == name:
            return {e.strip() for e in (match.group(2) or "").split(",") if e.strip()}
    return set()


def test_the_servers_dependencies_are_the_two_the_owner_approved() -> None:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text())
    lock = tomllib.loads((REPO / "uv.lock").read_text())
    declared = declared_dependencies(pyproject)
    assert declared == APPROVED
    assert unapproved(declared) == set()
    assert declared_extras(pyproject, "psycopg") == PSYCOPG_EXTRAS
    closure = runtime_closure(lock)
    assert {"cryptography", "psycopg", "psycopg-binary", "psycopg-pool"} <= closure
    assert model_clients_in(declared | closure) == set()


def test_the_dependency_check_fails_on_a_third_dependency() -> None:
    planted = {
        "project": {
            "dependencies": ["cryptography>=46", "psycopg[binary,pool]==3.3.9", "SQLAlchemy>=2"]
        }
    }
    assert unapproved(declared_dependencies(planted)) == {"sqlalchemy"}
    assert declared_extras(planted, "psycopg") == PSYCOPG_EXTRAS


def test_the_dependency_check_finds_a_planted_model_client() -> None:
    planted = {"project": {"dependencies": ["cryptography>=46", "OpenAI>=1.0", "langchain_core"]}}
    assert model_clients_in(declared_dependencies(planted)) == {"openai", "langchain-core"}
    lock = {
        "package": [
            {"name": "culture-chat", "dependencies": [{"name": "cryptography"}]},
            {"name": "cryptography", "dependencies": [{"name": "sentence_transformers"}]},
        ]
    }
    assert model_clients_in(runtime_closure(lock)) == {"sentence-transformers"}
    lock["package"][0]["dependencies"].append({"name": "psycopg", "extra": ["pool"]})
    lock["package"].append(
        {"name": "psycopg", "optional-dependencies": {"pool": [{"name": "openai"}]}}
    )
    assert model_clients_in(runtime_closure(lock)) == {"sentence-transformers", "openai"}


# -- no module opens an IRC connection ------------------------------------------

IRC_MODULES = re.compile(r"(^|\.)(irc|pydle|bottom|miniirc|ircrobots|irc3)(\.|$)|twisted\.words")
IRC_LINE = re.compile(r"^(NICK|USER|PASS|PRIVMSG|NOTICE|JOIN|CAP|SASL|AUTHENTICATE)\s")
IRC_PORTS = {6667, 6697, 7000, 6660, 6668, 6669}
#: Network clients no module but the two gateways imports: HTTP (and XML-RPC over it), WebSocket
#: and gRPC.
HTTP_CLIENTS = re.compile(
    r"^(urllib\.request|http\.client|requests|httpx|aiohttp|urllib3|xmlrpc\.client|websockets"
    r"|grpc)(\.|$)"
)


#: The two modules allowed an HTTP client: the embed and compact programs' gateway clients, which
#: call the model gateway (the owner's answer to q1 of the D3 part two spec lifts the ban for the
#: embed and compact modules by name). The ban stays for every other module, the node and the web
#: program included; the IRC checks apply to these modules too.
HTTP_ALLOWED = frozenset({"culture_chat/embed/gateway.py", "culture_chat/compact/gateway.py"})


def irc_and_model_faults(source: str, http_allowed: bool = False) -> list[str]:
    """IRC client imports, IRC command lines and ports, and HTTP clients (how models are called)."""
    faults = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            # ``from http import client`` names the module through the imported name
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        for name in names:
            if IRC_MODULES.search(name) or (HTTP_CLIENTS.search(name) and not http_allowed):
                faults.append(f"imports {name}")
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str) and IRC_LINE.match(node.value):
                faults.append(f"IRC line {node.value[:20]!r}")
            if isinstance(node.value, int) and node.value in IRC_PORTS:
                faults.append(f"IRC port {node.value}")
    return faults


def test_no_culture_chat_module_opens_an_irc_connection_or_calls_a_model() -> None:
    found = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        name = path.relative_to(REPO).as_posix()
        faults = irc_and_model_faults(path.read_text(encoding="utf-8"), name in HTTP_ALLOWED)
        if faults:
            found[name] = faults
    assert found == {}


def test_the_http_client_ban_is_lifted_for_the_gateway_modules_only() -> None:
    importers = sorted(
        path.relative_to(REPO).as_posix()
        for path in PACKAGE.rglob("*.py")
        if any(f.startswith("imports") for f in irc_and_model_faults(path.read_text("utf-8")))
    )
    assert importers == sorted(HTTP_ALLOWED)  # it is used, and nowhere else
    planted = "import http.client\nimport irc.client\n"
    assert irc_and_model_faults(planted, http_allowed=True) == ["imports irc.client"]


def test_the_irc_check_finds_a_planted_connection() -> None:
    assert irc_and_model_faults("from http import client\n") == ["imports http.client"]
    planted = (
        "import socket\nimport irc.client\nfrom urllib.request import urlopen\n"
        "s = socket.create_connection(('127.0.0.1', 6667))\n"
        "s.send(b'x')\nline = 'NICK thor-bot\\r\\n'\n"
    )
    faults = irc_and_model_faults(planted)
    assert "imports irc.client" in faults
    assert "imports urllib.request" in faults
    assert "IRC port 6667" in faults
    assert any(f.startswith("IRC line") for f in faults)


# -- the client, the CLI and the accounts modules never load psycopg ------------

DRIVER_MODULES = ("psycopg", "psycopg_pool", "psycopg_binary", "psycopg_c")

#: Imports every module of the CLI (each verb group), the client and both accounts modules.
_IMPORT_PROBE = """
import importlib, pkgutil, sys
names = {sys.argv[1]}
for name in names:
    importlib.import_module(name)
import culture_chat.cli as cli
for info in pkgutil.walk_packages(cli.__path__, "culture_chat.cli."):
    importlib.import_module(info.name)
cli._build_parser()
print(" ".join(sorted(m for m in sys.modules if m.split(".")[0] in {drivers})))
"""

SURFACES = ("culture_chat.client", "culture_chat.person_client", "culture_chat.server.accounts")


def driver_modules_loaded(extra: tuple[str, ...] = ()) -> set[str]:
    """Import the surfaces (plus ``extra``) in a fresh interpreter; the driver modules it loaded."""
    code = _IMPORT_PROBE.replace("{sys.argv[1]}", repr(SURFACES + extra)).replace(
        "{drivers}", repr(set(DRIVER_MODULES))
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    return set(done.stdout.split())


def test_the_client_cli_and_accounts_load_no_psycopg_in_a_fresh_process() -> None:
    assert driver_modules_loaded() == set()


def test_the_fresh_process_check_sees_a_planted_psycopg_import() -> None:
    assert "psycopg" in driver_modules_loaded(("culture_chat.db.connect",))
