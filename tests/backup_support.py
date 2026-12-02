"""How a test finds ``pg_dump`` and ``pg_restore``: on PATH, else in the test container.

``scripts/test-postgres.py`` names the throwaway container it started in
``CULTURE_CHAT_TEST_PG_CONTAINER``; the tools run there through ``docker exec``. With neither
on PATH nor a container, the test fails with the reason: it is never skipped.
"""

from __future__ import annotations

import os
import shutil

import pytest


def tools(dsn: str) -> dict:
    """Keyword arguments for ``dump`` and ``restore`` (the tools and the address they get)."""
    if shutil.which("pg_dump") and shutil.which("pg_restore"):
        return {"pg_dump": None, "pg_restore": None, "tool_dsn": None}
    name = os.environ.get("CULTURE_CHAT_TEST_PG_CONTAINER", "")
    if not name.startswith("culture-chat-test-pg-"):
        pytest.fail(
            "NOT VERIFIED: pg_dump and pg_restore are not on PATH and no throwaway test "
            "container is named in CULTURE_CHAT_TEST_PG_CONTAINER; run the suite through "
            "scripts/test-postgres.py or install the PostgreSQL 17 client tools"
        )
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    inside = make_conninfo(
        "", host="127.0.0.1", port="5432", user="postgres", dbname=conninfo_to_dict(dsn)["dbname"]
    )
    prefix = f"docker exec -i {name}"
    return {
        "pg_dump": f"{prefix} pg_dump",
        "pg_restore": f"{prefix} pg_restore",
        "tool_dsn": inside,
    }
