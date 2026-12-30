"""Native PostgreSQL check of HQ's one waiting-question definition (#789).

HQ's Home line, "Needs you" tile, question overlay and Decisions page all
count from web/lib/questions-waiting.ts. This runs that module's exact
queries (captured by web/scripts/hq-sql-dump.cjs) on a scratch Postgres and
checks that the count and the rows agree, on the queue shape seen in the
minionsy sweep: 33 questions and 6 PRs ready to merge, plus rows that must
never count. Each test uses its own schema; CI runs this file in the
tenant-isolation job, where a skip fails the job.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")
WEB = Path(__file__).resolve().parent.parent / "web"
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
OTHER = "9d24dd7e-5815-422c-99fc-88ded489e458"
NOW = datetime(2026, 12, 29, 23, 0, tzinfo=UTC)

# The production columns (information_schema, Dec 30).
_TABLE = """
CREATE TABLE questions (
    id TEXT PRIMARY KEY, project TEXT NOT NULL, status TEXT NOT NULL,
    target_role TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL, payload JSONB NOT NULL,
    tenant_id UUID NOT NULL
)
"""


@pytest.fixture
def conn() -> Any:
    import psycopg

    schema = "hqq_" + uuid4().hex
    assert PG
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
        try:
            c.execute(f"SET search_path TO {schema}")
            c.execute(_TABLE)
            yield c
        finally:
            c.execute(f"DROP SCHEMA {schema} CASCADE")


def _q(conn: Any, status: str, *, tenant: str = T, n: int = 1, **payload: Any) -> None:
    for i in range(n):
        conn.execute(
            "INSERT INTO questions VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                str(uuid4()),
                "go-tally",
                status,
                payload.get("target_role", "owner"),
                NOW - timedelta(minutes=i),
                json.dumps(payload),
                tenant,
            ),
        )


def _hq(conn: Any, fn: str) -> list[dict[str, Any]]:
    """Run one lib/questions-waiting.ts reader's exact SQL for tenant T."""
    out = subprocess.run(
        ["node", str(WEB / "scripts/hq-sql-dump.cjs"), "lib/questions-waiting.ts", fn, "--db", T],
        cwd=WEB,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    q = json.loads(out.stdout)
    text = re.sub(r"\$(\d+)", "%s", q["text"].replace("%", "%%"))
    cur = conn.execute(text, tuple(q["values"]))
    names = [d.name for d in cur.description or []]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def test_the_count_and_the_rows_are_one_definition(conn: Any) -> None:
    _q(conn, "asked", n=15, kind="floor_waiver")
    _q(conn, "asked", n=17, kind="sprint_review")
    _q(conn, "escalated", n=1)
    _q(conn, "asked", n=6, kind="merge_pr")
    # Never waiting on the owner:
    _q(conn, "asked", answer="done")  # answered, status not yet moved
    _q(conn, "asked", target_role="principal_engineer")  # the PE settles it
    _q(conn, "decided")
    _q(conn, "dropped")
    _q(conn, "asked", tenant=OTHER, n=4)
    # Does wait: a PE question the CTO holds, and an open one.
    _q(conn, "asked", target_role="principal_engineer", authority="cto")
    _q(conn, "open")

    (counts,) = _hq(conn, "waitingQuestionCounts")
    rows = _hq(conn, "waitingQuestionRows")
    kinds = [(r["payload"] or {}).get("kind") for r in rows]
    assert counts["total"] == 35  # 15 + 17 + 1 + 1 (CTO-held) + 1 (open)
    assert counts["ready_to_merge"] == 6
    assert len(rows) == counts["total"] + counts["ready_to_merge"]
    assert sum(1 for k in kinds if k != "merge_pr") == counts["total"]
    assert sum(1 for k in kinds if k == "merge_pr") == counts["ready_to_merge"]
    # Stable: the same rows in the same order on a second read.
    assert [r["id"] for r in _hq(conn, "waitingQuestionRows")] == [r["id"] for r in rows]
