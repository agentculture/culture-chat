"""Acceptance: no model or embedding client among the dependencies, no IRC connection in the code.

Each check is a function run twice: on the real package, where it must find
nothing, and on a planted sample, where it must find the fault (so a check that
silently finds nothing cannot pass).
"""

from __future__ import annotations

import ast
import re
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
    """Every package the root needs at run time, by walking ``uv.lock`` (dev groups excluded)."""
    packages = {_norm(p["name"]): p for p in lock["package"]}
    seen: set[str] = set()
    todo = [_norm(root)]
    while todo:
        name = todo.pop()
        for dep in packages.get(name, {}).get("dependencies", []):
            dep_name = _norm(dep["name"])
            if dep_name not in seen:
                seen.add(dep_name)
                todo.append(dep_name)
    return seen


def declared_dependencies(pyproject: dict) -> set[str]:
    deps = pyproject["project"].get("dependencies", [])
    return {_norm(re.split(r"[\s<>=!~;\[]", d, maxsplit=1)[0]) for d in deps}


def test_the_servers_dependencies_hold_no_model_or_embedding_client() -> None:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text())
    lock = tomllib.loads((REPO / "uv.lock").read_text())
    declared = declared_dependencies(pyproject)
    assert declared == {"cryptography"}  # the one dependency the owner approved
    closure = runtime_closure(lock)
    assert "cryptography" in closure
    assert model_clients_in(declared | closure) == set()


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


# -- no module opens an IRC connection ------------------------------------------

IRC_MODULES = re.compile(r"(^|\.)(irc|pydle|bottom|miniirc|ircrobots|irc3)(\.|$)|twisted\.words")
IRC_LINE = re.compile(r"^(NICK|USER|PASS|PRIVMSG|NOTICE|JOIN|CAP|SASL|AUTHENTICATE)\s")
IRC_PORTS = {6667, 6697, 7000, 6660, 6668, 6669}
HTTP_CLIENTS = re.compile(r"^(urllib\.request|http\.client|requests|httpx|aiohttp|urllib3)(\.|$)")


def irc_and_model_faults(source: str) -> list[str]:
    """IRC client imports, IRC command lines, IRC ports, and HTTP clients (how a model is called)."""
    faults = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            if IRC_MODULES.search(name):
                faults.append(f"imports {name}")
            if HTTP_CLIENTS.search(name):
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
        faults = irc_and_model_faults(path.read_text(encoding="utf-8"))
        if faults:
            found[str(path.relative_to(REPO))] = faults
    assert found == {}


def test_the_irc_check_finds_a_planted_connection() -> None:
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
