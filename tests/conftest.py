"""Pytest fixtures shared across test modules."""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from culture_chat import paths
from tests import pg_support
from tests.smoke_support import build_fixture

# -- the developer's real state directory is never used ------------------------------------
#
# ``doctor`` and ``service status`` read the state directory (and open its ``node.db``) when a
# test runs them. Every test process gets a temporary one instead: this process and every process
# it starts inherit ``CULTURE_CHAT_STATE_DIR`` (set here, before any test runs, and per test by
# ``_private_state_dir``), and no ``server.yaml`` names a node, so no real unit is read. In this
# process ``paths.state_dir`` fails a test that resolves the real directory
# (``tests/test_state_isolation.py`` checks this process and a child).

_ORIGINAL_STATE_DIR = paths.state_dir
_UNSET = {k: v for k, v in os.environ.items() if k != "CULTURE_CHAT_STATE_DIR"}
#: The real state directories: as this environment names it, and the default without the variable.
REAL_STATE_DIRS = frozenset(
    p.absolute() for p in (_ORIGINAL_STATE_DIR(), _ORIGINAL_STATE_DIR(_UNSET))
)
os.environ["CULTURE_CHAT_STATE_DIR"] = tempfile.mkdtemp(prefix="cc-test-state-")
os.environ["CULTURE_SERVER_YAML"] = os.path.join(os.environ["CULTURE_CHAT_STATE_DIR"], "none.yaml")


def _guarded_state_dir(env: Mapping[str, str] | None = None) -> Path:
    found = _ORIGINAL_STATE_DIR(env)
    if env is None and found.absolute() in REAL_STATE_DIRS:
        raise AssertionError(f"a test resolved the real state directory {found}")
    return found


def pytest_collection_finish(session) -> None:
    """Bind every imported name of ``paths.state_dir`` to the guard (modules imported later
    bind it from ``paths``, which holds the guard by then)."""
    paths.state_dir = _guarded_state_dir
    for name, module in list(sys.modules.items()):
        if not name.startswith("culture_chat") or module is None:
            continue
        for attr, value in list(vars(module).items()):
            if value is _ORIGINAL_STATE_DIR:
                setattr(module, attr, _guarded_state_dir)


@pytest.fixture(autouse=True)
def _private_state_dir(tmp_path_factory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Each test's own state directory (not created: a program makes it when it needs it)."""
    state = tmp_path_factory.mktemp("state") / "culture-chat"
    monkeypatch.setenv("CULTURE_CHAT_STATE_DIR", str(state))
    monkeypatch.setenv("CULTURE_SERVER_YAML", str(state.parent / "no-server.yaml"))
    return state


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
