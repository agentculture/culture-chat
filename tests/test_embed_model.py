"""The embedding model is a setting of the node: ``model`` and ``prompt_name`` in ``embed.json``.

The embed program sends the configured model and prompt name (no ``prompt_name`` field when it is
``null``), the web program reads the same file's model (the default when the file is missing, the
model it read last while the file cannot be used), and ``status`` names the model the program said it asks for.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from culture_chat.embed import gateway as gw
from culture_chat.embed.config import (
    MAX_MODEL,
    MAX_PROMPT_NAME,
    MODEL,
    PROMPT_NAME,
    ConfigError,
    load,
    model_of,
    parse,
)
from culture_chat.observe import files, report
from culture_chat.web.vectors import configured_model
from tests.embed_support import stand_in

GATEWAY = "http://127.0.0.1:4000"
OTHER = "Qwen/Qwen3-Embedding-0.6B"
TEXT = "hello there"
EMBED_JSON = "embed.json"
#: The keys of a request and of the file, named once.
KEY, PROMPT = "model", "prompt_name"
QUERY = "query"


def _key() -> str:
    return "k-" + os.urandom(8).hex()


def _config(**extra: object) -> dict:
    return {"gateway": GATEWAY, **extra}


def test_without_the_keys_the_defaults_hold() -> None:
    found = parse(_config())
    assert (found.model, found.prompt_name) == (MODEL, PROMPT_NAME)


def test_a_model_and_a_prompt_name_are_taken() -> None:
    found = parse(_config(model=OTHER, prompt_name=QUERY))
    assert (found.model, found.prompt_name) == (OTHER, QUERY)


def test_a_null_prompt_name_means_none_is_sent() -> None:
    assert parse(_config(model=OTHER, prompt_name=None)).prompt_name is None


def test_the_longest_names_are_taken() -> None:
    found = parse(_config(model="m" * MAX_MODEL, prompt_name="p" * MAX_PROMPT_NAME))
    assert len(found.model) == MAX_MODEL


@pytest.mark.parametrize(
    KEY,
    ["", "two words", "tab\there", "line\nbreak", "é-model", "m" * (MAX_MODEL + 1), 7, None, []],
)
def test_a_model_that_is_not_a_plain_name_is_refused(model: object) -> None:
    data = _config(model=model)
    with pytest.raises(ConfigError, match="model is 1 to 200 characters"):
        parse(data)


@pytest.mark.parametrize(
    "prompt", ["", "a prompt", "x\x00", "p" * (MAX_PROMPT_NAME + 1), 3, False, {}]
)
def test_a_prompt_name_that_is_not_a_plain_name_is_refused(prompt: object) -> None:
    data = _config(prompt_name=prompt)
    with pytest.raises(ConfigError, match="prompt_name is 1 to 64 characters"):
        parse(data)


def test_the_request_carries_the_configured_model_and_prompt_name() -> None:
    with stand_in() as fake:
        address = fake.server.server_address[:2]
        vector = gw.Gateway(address, _key(), model=OTHER, prompt_name=QUERY).embed(TEXT)
    assert len(vector) == 256
    assert fake.counts.bodies == [{KEY: OTHER, "input": TEXT, "dimensions": 256, PROMPT: QUERY}]


def test_a_null_prompt_name_sends_no_such_field() -> None:
    with stand_in() as fake:
        address = fake.server.server_address[:2]
        gw.Gateway(address, _key(), model=OTHER, prompt_name=None).embed(TEXT)
    assert fake.counts.bodies == [{KEY: OTHER, "input": TEXT, "dimensions": 256}]


def test_the_web_reads_the_model_of_the_file(tmp_path: Path) -> None:
    path = tmp_path / EMBED_JSON
    path.write_text(json.dumps(_config(model=OTHER, prompt_name=None)))
    assert model_of(path) == OTHER


def test_the_web_reads_the_model_without_a_usable_gateway(tmp_path: Path) -> None:
    path = tmp_path / EMBED_JSON
    path.write_text(json.dumps({KEY: OTHER}))
    assert model_of(path) == OTHER


@pytest.mark.parametrize(
    "text",
    [None, "not json", "[1, 2]", json.dumps({KEY: "two words"}), json.dumps({KEY: ""})],
)
def test_the_web_falls_back_to_the_default_model(tmp_path: Path, text: str | None) -> None:
    path = tmp_path / EMBED_JSON
    if text is not None:
        path.write_text(text)
    assert model_of(path) == MODEL


def test_status_names_the_model_the_program_asks_for(tmp_path: Path) -> None:
    doc = {KEY: OTHER, "waiting": 2, "holding": False, "failing": None}
    files.write(tmp_path, files.EMBED_FILE, dict(doc, progress_at=time.time(), progress_within=60))
    found = report.collect(tmp_path)
    assert found["embed"][KEY] == OTHER
    assert f"embed: running; model {OTHER}; 2 waiting to be embedded" in report.lines(found)[1]


def test_status_without_a_model_says_none(tmp_path: Path) -> None:
    doc = {"waiting": 0, "holding": False, "failing": None}
    files.write(tmp_path, files.EMBED_FILE, dict(doc, progress_at=time.time(), progress_within=60))
    assert KEY not in report.lines(report.collect(tmp_path))[1]


UNUSABLE = [
    b"not json",
    b"\xff\xfe{}",
    b"[" * 100_000 + b"]" * 100_000,
    b"[1, 2]",
    json.dumps({KEY: "two words"}).encode(),
]
UNUSABLE_IDS = ["not-json", "not-utf8", "nested-too-deep", "a-list", "a-bad-name"]


@pytest.mark.parametrize("raw", UNUSABLE, ids=UNUSABLE_IDS)
def test_the_web_keeps_the_model_it_read_last_while_the_file_cannot_be_used(
    tmp_path: Path, raw: bytes
) -> None:
    path = tmp_path / EMBED_JSON
    path.write_bytes(raw)
    assert model_of(path, OTHER) == OTHER


def test_the_web_takes_the_default_when_the_file_is_gone(tmp_path: Path) -> None:
    assert model_of(tmp_path / EMBED_JSON, OTHER) == MODEL


@pytest.mark.parametrize("raw", UNUSABLE[:3], ids=UNUSABLE_IDS[:3])
def test_the_embed_program_refuses_a_file_that_is_not_json(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / EMBED_JSON
    path.write_bytes(raw)
    with pytest.raises(ConfigError, match="is not JSON"):
        load(path)


def test_the_web_program_keeps_the_last_model_through_an_unusable_file(tmp_path: Path) -> None:
    path = tmp_path / EMBED_JSON
    path.write_text(json.dumps({KEY: OTHER}))
    first = asyncio.run(configured_model(path))
    path.write_text("{")  # caught half written
    held = asyncio.run(configured_model(path))
    path.unlink()
    gone = asyncio.run(configured_model(path))
    assert [first, held, gone] == [OTHER, OTHER, MODEL]


def test_the_web_program_started_on_an_unusable_file_draws_the_default(tmp_path: Path) -> None:
    path = tmp_path / EMBED_JSON
    path.write_text("{")
    assert asyncio.run(configured_model(path)) == MODEL
