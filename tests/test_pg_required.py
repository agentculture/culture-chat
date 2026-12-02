"""No Postgres stops the run; CI provides one. Nothing is skipped for lack of a database."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import yaml

from tests.pg_support import RUN_UID_ENV, TEST_DSN_ENV

REPO = Path(__file__).resolve().parent.parent
IMAGE = "pgvector/pgvector:pg17"


def _nested_pytest(dsn: str | None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in (TEST_DSN_ENV, RUN_UID_ENV)}
    env.pop("PYTEST_XDIST_WORKER", None)
    if dsn is not None:
        env[TEST_DSN_ENV] = dsn
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "tests/test_cli.py"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_with_the_variable_unset_the_run_stops_with_an_error_naming_it() -> None:
    done = _nested_pytest(None)
    text = done.stdout + done.stderr
    assert done.returncode != 0
    assert f"ERROR: no reachable Postgres for the test suite: set {TEST_DSN_ENV}" in text
    assert "passed" not in text
    assert "skipped" not in text


def test_with_no_postgres_answering_the_run_stops_with_an_error(pg_admin_dsn: str) -> None:
    from psycopg.conninfo import make_conninfo

    done = _nested_pytest(make_conninfo(pg_admin_dsn, port="1", connect_timeout="5"))
    text = done.stdout + done.stderr
    assert done.returncode != 0
    assert f"{TEST_DSN_ENV} could not connect" in text
    assert "passed" not in text
    assert "skipped" not in text


def _test_jobs() -> list[tuple[str, dict]]:
    jobs = []
    for workflow in ("tests.yml", "publish.yml"):
        data = yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text())
        for name, job in data["jobs"].items():
            steps = " ".join(str(s.get("run", "")) for s in job.get("steps", []))
            if "pytest" in steps:
                jobs.append((f"{workflow}:{name}", job))
    return jobs


def test_every_ci_job_that_runs_the_tests_has_the_postgres_service() -> None:
    jobs = _test_jobs()
    assert len(jobs) >= 2  # tests.yml's test job and publish.yml's
    for name, job in jobs:
        service = job.get("services", {}).get("postgres", {})
        assert service.get("image") == IMAGE, name
        assert any(str(p).startswith("5432:") for p in service.get("ports", [])), name
        assert job.get("env", {}).get(TEST_DSN_ENV, "").startswith("postgresql://"), name
