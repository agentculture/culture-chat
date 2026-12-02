#!/usr/bin/env python3
"""Run the test suite against a throwaway Postgres 17 with pgvector in a container.

    uv run python scripts/test-postgres.py -n auto          # the full suite
    uv run python scripts/test-postgres.py tests/test_db_program.py -v

It starts ``pgvector/pgvector:pg17`` under a name of its own
(``culture-chat-test-pg-<random>``), published on 127.0.0.1 only, on a port Docker picks
free, with trust authentication (so no password exists to leak) and durability turned off.
It waits until the server answers over TCP, runs ``pytest`` with ``CULTURE_CHAT_TEST_PG_DSN``
pointing at it, and removes the container when pytest ends, whatever the outcome. It never
touches a container it did not start. The arguments are passed to pytest unchanged; the exit
code is pytest's.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid

IMAGE = "pgvector/pgvector:pg17"
TEST_DSN_ENV = "CULTURE_CHAT_TEST_PG_DSN"
CONTAINER_ENV = "CULTURE_CHAT_TEST_PG_CONTAINER"  # the backup test runs pg_dump in it
READY_WAIT = 90.0


def _docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"test-postgres: docker {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def start(name: str) -> int:
    """Start the container; return the host port Docker gave it on 127.0.0.1."""
    _docker(
        "run", "--detach", "--rm", "--name", name,
        "--publish", "127.0.0.1::5432",
        "--env", "POSTGRES_HOST_AUTH_METHOD=trust",
        "--env", "POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8",
        IMAGE,
        "-c", "fsync=off", "-c", "synchronous_commit=off", "-c", "full_page_writes=off",
    )  # fmt: skip
    mapping = _docker("port", name, "5432/tcp").splitlines()[0]
    host, _, port = mapping.rpartition(":")
    if host != "127.0.0.1":
        raise SystemExit(f"test-postgres: the port was published on {host}, not 127.0.0.1")
    return int(port)


def wait_ready(dsn: str) -> None:
    """Wait until a TCP connection answers ``SELECT 1``.

    The image's first-start server listens on its Unix socket only, so a TCP answer means
    initialisation has finished and the real server is up.
    """
    import psycopg

    deadline = time.monotonic() + READY_WAIT
    while True:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn:
                conn.execute("SELECT 1")
            return
        except psycopg.OperationalError as exc:
            if time.monotonic() > deadline:
                raise SystemExit(f"test-postgres: the server never answered: {exc}") from exc
            time.sleep(0.25)


def main(argv: list[str]) -> int:
    name = f"culture-chat-test-pg-{uuid.uuid4().hex[:10]}"
    try:
        port = start(name)
        dsn = f"postgresql://postgres@127.0.0.1:{port}/postgres"
        wait_ready(dsn)
        print(f"test-postgres: {name} on 127.0.0.1:{port}", file=sys.stderr)
        env = {**os.environ, TEST_DSN_ENV: dsn, CONTAINER_ENV: name}
        return subprocess.run([sys.executable, "-m", "pytest", *argv], env=env).returncode
    finally:
        subprocess.run(["docker", "rm", "--force", name], capture_output=True, check=False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
