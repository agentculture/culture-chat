"""The pages' own files: the stylesheet, the scripts and the icon, served from the package.

They are read once from ``culture_chat/web/static/`` (shipped in the wheel) and served by the
web program itself, so the page's content security policy can allow ``'self'`` and nothing
else. Each is served at ``/static/<version>/<name>``, where ``<version>`` is a hash of every
file's content: a page always names the files of the program that rendered it, and the scripts'
relative imports stay inside the same version. Every response says ``Cache-Control: no-store``
(the program's header for everything), so a browser never runs a script left from before an
upgrade. Nothing personal is in any of them.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"
#: The content type of each kind of file served; any other file is not served.
TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}


@dataclass(frozen=True)
class Asset:
    path: str  # the URL path, ``/static/<version>/<name>``
    body: bytes
    content_type: str


def read_files(root: Path = STATIC_DIR) -> dict[str, bytes]:
    """Every servable file under ``root`` by its name relative to it (``js/main.js``)."""
    found: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in TYPES:
            found[path.relative_to(root).as_posix()] = path.read_bytes()
    return found


def version_of(files: dict[str, bytes]) -> str:
    """A short hash of every file's name and content: it changes when any file does."""
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    return digest.hexdigest()[:16]


def load(root: Path = STATIC_DIR) -> tuple[str, dict[str, Asset]]:
    files = read_files(root)
    version = version_of(files)
    assets = {}
    for name, body in files.items():
        path = f"/static/{version}/{name}"
        assets[path] = Asset(path, body, TYPES[Path(name).suffix])
    return version, assets


VERSION, ASSETS = load()


def url(name: str) -> str:
    """The path a page names a file by (``app.css``, ``js/main.js``)."""
    path = f"/static/{VERSION}/{name}"
    if path not in ASSETS:
        raise KeyError(name)
    return path
