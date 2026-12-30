"""Native PostgreSQL check of HQ's one waiting-question definition (#789).

HQ's Home line, "Needs you" tile, question overlay and Decisions page all
count and list from web/lib/questions-waiting.ts, and /api/questions reads
lib/queries.ts openQuestionsQuery in one snapshot with it. This runs those
exact queries (captured by web/scripts/hq-sql-dump.cjs) on a scratch
Postgres: the counts and the pages agree, past the 200-row page too, in the
one priority, and a question settled mid-read can't make them disagree
(Dot's #804 hold). Each test uses its own schema; CI runs this file in the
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
);
-- Only what openQuestionsQuery's lookups read.
CREATE TABLE agent_profiles (tenant_id UUID, agent_id TEXT, display_name TEXT);
CREATE TABLE engineer_runs (tenant_id UUID, pr_url TEXT, pr_state TEXT, payload JSONB,
    completed_at TIMESTAMPTZ);
CREATE TABLE decisions (tenant_id UUID, id TEXT, status TEXT);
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


def _q(
    conn: Any,
    status: str,
    *,
    tenant: str = T,
    n: int = 1,
    at: datetime = NOW,
    **payload: Any,
) -> list[str]:
    ids = []
    for i in range(n):
        qid = str(uuid4())
        ids.append(qid)
        conn.execute(
            "INSERT INTO questions VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                qid,
                "go-tally",
                status,
                payload.get("target_role", "owner"),
                at - timedelta(minutes=i),
                json.dumps(payload),
                tenant,
            ),
        )
    return ids


def _sql(
    fn: str, *args: Any, file: str = "lib/questions-waiting.ts"
) -> tuple[str, tuple[Any, ...]]:
    """One HQ reader's exact SQL for tenant T, as psycopg text and values."""
    argv = [a if isinstance(a, str) else json.dumps(a) for a in args]
    out = subprocess.run(
        ["node", str(WEB / "scripts/hq-sql-dump.cjs"), file, fn, "--db", T, *argv],
        cwd=WEB,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    q = json.loads(out.stdout)
    return re.sub(r"\$(\d+)", "%s", q["text"].replace("%", "%%")), tuple(q["values"])


def _run(conn: Any, text: str, values: tuple[Any, ...]) -> list[dict[str, Any]]:
    cur = conn.execute(text, values)
    names = [d.name for d in cur.description or []]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def _snap(conn: Any, opts: dict[str, Any] | None = None) -> dict[str, Any]:
    (row,) = _run(conn, *_sql("waitingSnapshotQuery", opts or {}))
    return row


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

    snap = _snap(conn)
    assert snap["total"] == 35  # 15 + 17 + 1 + 1 (CTO-held) + 1 (open)
    assert snap["merge_requests"] == 6
    assert len(snap["question_rows"]) == snap["question_after"] == 35
    assert len(snap["merge_rows"]) == snap["merge_after"] == 6
    assert all(r["payload"].get("kind") != "merge_pr" for r in snap["question_rows"])
    assert all(r["payload"].get("kind") == "merge_pr" for r in snap["merge_rows"])
    # The counts alone are the same statement with empty pages.
    counts = _snap(conn, {"limit": 0})
    assert (counts["total"], counts["merge_requests"]) == (35, 6)
    assert counts["question_rows"] == [] and counts["question_after"] == 35
    # Stable: the same rows in the same order on a second read.
    assert [r["id"] for r in _snap(conn)["question_rows"]] == [
        r["id"] for r in snap["question_rows"]
    ]


def test_past_the_page_nothing_is_hidden_and_urgent_comes_first(conn: Any) -> None:
    """Dot's probe: 201 owner questions and one newer merge prompt, plus an urgent one."""
    _q(conn, "asked", n=201, at=NOW - timedelta(days=1))
    merge = _q(conn, "asked", kind="merge_pr", at=NOW)
    urgent = _q(conn, "asked", at=NOW, decide_at=(NOW + timedelta(hours=2)).isoformat())

    snap = _snap(conn)
    assert snap["total"] == 202
    assert snap["merge_requests"] == 1
    # The merge prompt is on its own page, never pushed off by questions.
    assert [r["id"] for r in snap["merge_rows"]] == merge
    rows = snap["question_rows"]
    assert len(rows) == 200
    assert rows[0]["id"] == urgent[0]  # nearest deadline first, though newest
    assert snap["question_after"] - len(rows) == 2  # remaining, said out loud

    # Continue after the page's last row: exactly the two left, none twice.
    nxt = _snap(conn, {"afterQuestion": rows[-1]["cursor"]})
    rest = nxt["question_rows"]
    assert len(rest) == 2 and nxt["question_after"] == 2
    seen = {r["id"] for r in rows}
    assert not seen & {r["id"] for r in rest}
    all_ids = {
        r[0]
        for r in conn.execute(
            "SELECT id FROM questions WHERE COALESCE(payload->>'kind', '') <> 'merge_pr'"
        ).fetchall()
    }
    assert seen | {r["id"] for r in rest} == all_ids
    # The cursor is the SQL's order: the rows came back in cursor order.
    cursors = [r["cursor"] for r in rows + rest]
    assert cursors == sorted(cursors)


def test_a_settle_mid_paging_skips_nothing_and_counts_stay_true(conn: Any) -> None:
    ids = _q(conn, "asked", n=205)
    page1 = _snap(conn)["question_rows"]
    # Settled between pages: one already shown, one not yet shown.
    shown = page1[10]["id"]
    later = next(i for i in ids if i not in {r["id"] for r in page1})
    conn.execute("UPDATE questions SET status = 'decided' WHERE id IN (%s, %s)", (shown, later))
    page2 = _snap(conn, {"afterQuestion": page1[-1]["cursor"]})
    got = {r["id"] for r in page1} | {r["id"] for r in page2["question_rows"]}
    assert got - {shown} == set(ids) - {shown, later}  # nothing skipped, the settled one gone
    assert page2["total"] == 203
    assert page2["question_after"] == len(page2["question_rows"]) == 4


def test_api_questions_reads_counts_and_rows_in_one_snapshot(conn: Any) -> None:
    """/api/questions: the counts and openQuestionsQuery in one REPEATABLE READ read."""
    import psycopg

    ids = _q(conn, "asked", n=3)
    _q(conn, "asked", n=2, kind="merge_pr")
    _q(conn, "dropped", decide_at=NOW.isoformat())  # recently settled: listed after
    schema = conn.execute("SELECT current_schema()").fetchone()[0]
    counts_sql = _sql("waitingSnapshotQuery", {"limit": 0})
    rows_sql = _sql("openQuestionsQuery", "null", file="lib/queries.ts")
    assert PG
    with psycopg.connect(PG) as reader:
        reader.execute(f"SET search_path TO {schema}")
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        (counts,) = _run(reader, *counts_sql)
        # A question is answered by someone else between the two reads.
        conn.execute(
            'UPDATE questions SET payload = payload || \'{"answer": "x"}\' WHERE id = %s', (ids[0],)
        )
        rows = _run(reader, *rows_sql)
        reader.rollback()
    waiting = [r for r in rows if r["waiting"]]
    assert counts["total"] == sum(1 for r in waiting if r["kind"] != "merge_pr") == 3
    assert counts["merge_requests"] == sum(1 for r in waiting if r["kind"] == "merge_pr") == 2
    assert ids[0] in {r["id"] for r in waiting}  # the same snapshot as the counts
    # Waiting first, questions before merge requests, settled last.
    order = [
        ("w" if r["waiting"] else "s") + ("m" if r["kind"] == "merge_pr" else "q") for r in rows
    ]
    assert order == ["wq"] * 3 + ["wm"] * 2 + ["sq"]
    # The same priority and cursor format as the snapshot.
    # (ids[0], answered since, has left the fresh snapshot.)
    snap = _snap(conn)
    assert [r["cursor"] for r in waiting if r["kind"] != "merge_pr" and r["id"] != ids[0]] == [
        r["cursor"] for r in snap["question_rows"]
    ]
