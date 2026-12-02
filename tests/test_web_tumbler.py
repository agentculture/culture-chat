"""The cited embeddings-tumbler script: unchanged from the pinned version, served by the program.

Design record Decision 6: the script is cited into culture-chat at a pinned version with its
checksum and licence. The record beside it (``embeddings-tumbler.PROVENANCE``) names the version,
the source and the sha256; this test fails when the file differs from it.
"""

from __future__ import annotations

import hashlib
import re

from culture_chat.web import assets

VENDOR = assets.STATIC_DIR / "vendor"
SCRIPT = VENDOR / "embeddings-tumbler.js"
RECORD = (VENDOR / "embeddings-tumbler.PROVENANCE").read_text(encoding="utf-8")


def _field(name: str) -> str:
    found = re.search(rf"^{name}:\s+(\S+)", RECORD, re.MULTILINE)
    assert found, name
    return found.group(1)


def test_the_script_is_the_pinned_version_byte_for_byte() -> None:
    body = SCRIPT.read_bytes()
    assert hashlib.sha256(body).hexdigest() == _field("sha256")
    assert _field("version") == "0.13.0"
    first = body.split(b"\n", 1)[0].decode()
    assert first.startswith(f"/*! embeddings-tumbler {_field('version')} ")
    assert f'ET.version = "{_field("version")}";'.encode() in body


def test_its_licence_travels_with_it() -> None:
    licence = (VENDOR / "embeddings-tumbler.LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in licence
    assert "Version 2.0, January 2004" in licence
    assert _field("licence") == "Apache"


def test_the_program_serves_it_and_not_its_record() -> None:
    path = assets.url("vendor/embeddings-tumbler.js")
    assert assets.ASSETS[path].body == SCRIPT.read_bytes()
    assert assets.ASSETS[path].content_type.startswith("text/javascript")
    served = {name.rsplit("/", 1)[-1] for name in assets.ASSETS}
    assert "embeddings-tumbler.PROVENANCE" not in served
    assert "embeddings-tumbler.LICENSE" not in served


def test_the_script_calls_no_network_api() -> None:
    code = SCRIPT.read_text(encoding="utf-8")
    for call in ("XMLHttpRequest", "WebSocket", "sendBeacon", "EventSource", "importScripts"):
        assert call not in code, call
    assert not re.search(r"(?<![A-Za-z_.])fetch\(", code)  # its loadFile takes the host's fetch
