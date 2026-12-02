"""Pytest fixtures shared across test modules."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests import pg_support
from tests.smoke_support import build_fixture


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A faithful fixture clone of the files the smoke check's config stage reads."""
    return build_fixture(tmp_path / "clone")


@pytest.fixture
def on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty PATH containing only the fake tools a test plants."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    return bin_dir


# -- Postgres (tests/pg_support.py says how the databases are isolated) --------


def _is_worker(config) -> bool:
    return hasattr(config, "workerinput")


def pytest_configure(config) -> None:
    pg_support.run_uid()  # fixed before xdist starts workers, which inherit the environment


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session) -> None:
    """Controller only: stop the run when no Postgres answers, then build the template."""
    config = session.config
    if _is_worker(config):
        return
    admin = pg_support.check_admin(os.environ.get(pg_support.TEST_DSN_ENV))
    name = f"{pg_support.DB_PREFIX}tpl_{pg_support.run_uid()}"
    pg_support.build_template(admin, name)
    config._chat_pg = (admin, name)


def pytest_sessionfinish(session, exitstatus) -> None:
    config = session.config
    made = getattr(config, "_chat_pg", None)
    if made and not _is_worker(config):
        pg_support.drop_database(*made)


@pytest.fixture(scope="session")
def pg_admin_dsn() -> str:
    """The address of the test server's admin database (may CREATE DATABASE)."""
    return pg_support.check_admin(os.environ.get(pg_support.TEST_DSN_ENV))


@pytest.fixture(scope="session")
def pg_dsn(pg_admin_dsn: str) -> Iterator[str]:
    """This worker's own database, cloned from the migrated template, dropped at the end."""
    uid = pg_support.run_uid()
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    name = f"{pg_support.DB_PREFIX}{uid}_{worker}"
    template = f"{pg_support.DB_PREFIX}tpl_{uid}"
    dsn = pg_support.create_database(pg_admin_dsn, name, template=template)
    try:
        yield dsn
    finally:
        pg_support.drop_database(pg_admin_dsn, name)


@pytest.fixture
def pg_conn(pg_dsn: str) -> Iterator:
    """An autocommit connection to this worker's database, its tables emptied first."""
    import psycopg

    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        pg_support.reset_database(conn)
        yield conn


@pytest.fixture
def fresh_db(pg_admin_dsn: str) -> Iterator[str]:
    """An empty database (no migration applied) for this test alone."""
    name = f"{pg_support.DB_PREFIX}{pg_support.run_uid()}_{os.urandom(4).hex()}"
    dsn = pg_support.create_database(pg_admin_dsn, name)
    try:
        yield dsn
    finally:
        pg_support.drop_database(pg_admin_dsn, name)
