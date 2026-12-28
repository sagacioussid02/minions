"""#751 item 1: where an approved order's time goes, from existing receipts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from minions.throughput.stages import (
    DecisionTimes,
    DeployTimes,
    MergeTimes,
    RunEvent,
    RunTimes,
    human,
    order_stages,
    render,
    summarize,
)

T0 = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
URL = "https://github.com/minionsy/go-tally/pull/12"


def h(n: float) -> datetime:
    return T0 + timedelta(hours=n)


def dec(did: str = "d1", status: str = "executed", **kw: object) -> DecisionTimes:
    base: dict[str, object] = {
        "decision_id": did, "project": "go-tally", "status": status,
        "created_at": T0, "resolved_at": h(2),
    }  # fmt: skip
    base.update(kw)
    return DecisionTimes(**base)  # type: ignore[arg-type]


def run(did: str = "d1", state: str = "succeeded", start: float = 3, end: float = 3.5,
        url: str | None = URL, opened: float = 3.4) -> RunTimes:  # fmt: skip
    events = (RunEvent(h(opened), "pr.opened", "note", f"PR opened: {url}"),) if url else ()
    return RunTimes(did, state, h(start), h(end), events)


def test_every_stage_of_a_merged_and_deployed_order() -> None:
    (o,) = order_stages(
        [dec()],
        [run()],
        [MergeTimes(URL, "succeeded", h(6))],
        [DeployTimes("go-tally", 12, h(7))],
    )
    assert o.seconds == {
        "owner_approval": 2 * 3600.0,
        "queue": 3600.0,
        "build": 0.4 * 3600,
        "review": 2.6 * 3600,
        "deploy": 3600.0,
    }
    assert o.merged and o.prs == [URL] and o.failure_seconds == 0


def test_a_missing_receipt_is_unknown_never_filled_in() -> None:
    (o,) = order_stages([dec()], [run()], [])
    assert o.seconds["review"] is None and o.seconds["deploy"] is None
    assert not o.merged
    (none,) = order_stages([dec()], [], [])
    assert none.seconds["queue"] is None and none.seconds["build"] is None


def test_unapproved_decisions_are_not_orders() -> None:
    rows = order_stages(
        [dec(status="pending", resolved_at=None), dec("d2", status="rejected")], [], []
    )
    assert rows == []


def test_failed_runs_are_counted_apart_and_the_first_claim_counts() -> None:
    failed = run(state="failed", start=2.5, end=3.0, url=None)
    (o,) = order_stages([dec()], [failed, run()], [MergeTimes(URL, "succeeded", h(5))])
    assert o.failed_runs == 1 and o.failure_seconds == 1800
    assert o.seconds["queue"] == 0.5 * 3600  # approved 2h, first run 2.5h


def test_a_failed_merge_is_not_a_merge_and_the_earliest_success_wins() -> None:
    merges = [
        MergeTimes(URL, "failed", h(4)),
        MergeTimes(URL, "succeeded", h(8)),
        MergeTimes(URL, "succeeded", h(6)),
    ]
    (o,) = order_stages([dec()], [run()], merges)
    assert o.seconds["review"] == (6 - 3.4) * 3600


def test_a_merge_of_another_pr_never_counts() -> None:
    other = "https://github.com/minionsy/go-tally/pull/13"
    (o,) = order_stages([dec()], [run()], [MergeTimes(other, "succeeded", h(5))])
    assert o.seconds["review"] is None


def test_a_deploy_of_the_same_pr_number_in_another_project_never_counts() -> None:
    (o,) = order_stages(
        [dec()], [run()], [MergeTimes(URL, "succeeded", h(6))], [DeployTimes("ts-tally", 12, h(7))]
    )
    assert o.seconds["deploy"] is None


def test_clock_skew_is_unknown_not_negative() -> None:
    (o,) = order_stages([dec(resolved_at=h(5))], [run(start=3)], [])
    assert o.seconds["queue"] is None


def test_summary_and_render_say_what_is_unknown() -> None:
    rows = order_stages(
        [dec("d1"), dec("d2"), dec("d3", type="bug")],
        [run("d1"), run("d2", url=None), run("d3")],
        [MergeTimes(URL, "succeeded", h(6))],
    )
    review = next(s for s in summarize(rows) if s.stage == "review")
    assert (review.known, review.unknown) == (2, 1)
    text = render(rows, title="fc6c42ab, last 7 days")
    assert "sprint orders: 2 approved" in text and "fixes and PR repairs: 1 approved" in text
    assert "unknown" in text
    assert render([], title="x").endswith("no approved orders in this window")


def test_human_durations() -> None:
    assert [human(None), human(30), human(600), human(3 * 3600), human(3 * 86400)] == [
        "unknown", "30s", "10m", "3.0h", "3.0d"
    ]  # fmt: skip


def test_the_reader_on_postgres(monkeypatch: object) -> None:
    """The reader's SQL against a migrated database, one tenant's rows only."""
    import os
    import uuid

    import pytest

    db = os.environ.get("MINIONS_TEST_DATABASE_URL")
    if not db:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.throughput.read import read_receipts

    # Its own schema, so a shared test database's tables are never touched.
    schema = f"throughput_{uuid.uuid4().hex[:12]}"
    from collections.abc import Iterator
    from contextlib import contextmanager

    import minions.db.connection as dbc

    @contextmanager
    def scoped_connect() -> Iterator[Any]:
        with psycopg.connect(db) as c:
            c.execute(f"SET search_path TO {schema}")
            yield c

    mp = pytest.MonkeyPatch()
    mp.setattr(dbc, "connect", scoped_connect)
    try:
        with psycopg.connect(db, autocommit=True) as conn:
            conn.execute(f"CREATE SCHEMA {schema}")
            conn.execute(f"SET search_path TO {schema}")
            # The columns the reader reads, as production has them.
            conn.execute(
                "CREATE TABLE decisions (id uuid PRIMARY KEY, project text, status text, "
                "type text, created_at timestamptz, resolved_at timestamptz, payload jsonb, "
                "tenant_id uuid);"
                "CREATE TABLE runs (id uuid PRIMARY KEY, tenant_id uuid, project text, "
                "kind text, subject jsonb, title text, state text, created_at timestamptz, "
                "started_at timestamptz, finished_at timestamptz, updated_at timestamptz);"
                "CREATE TABLE run_events (id bigserial PRIMARY KEY, run_id uuid, tenant_id uuid, "
                "at timestamptz, step text, status text, detail jsonb);"
                "CREATE TABLE deployments (id bigserial PRIMARY KEY, project text, pr_number int, "
                "detected_at timestamptz, verified_at timestamptz, tenant_id uuid);"
            )
            t, other = str(uuid.uuid4()), str(uuid.uuid4())
            d1, d2 = str(uuid.uuid4()), str(uuid.uuid4())
            for tid, did in ((t, d1), (other, d2)):
                conn.execute(
                    "INSERT INTO decisions (id, project, status, type, created_at, resolved_at, "
                    "payload, tenant_id) VALUES (%s, 'go-tally', 'executed', 'feature', %s, %s, "
                    "'{}'::jsonb, %s)",
                    (did, T0, h(2), tid),
                )
            run_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO runs (id, tenant_id, project, kind, subject, title, state, "
                "created_at, started_at, finished_at, updated_at) VALUES (%s, %s, 'go-tally', "
                "'sprint_task', %s::jsonb, 't', 'succeeded', %s, %s, %s, %s)",
                (run_id, t, f'{{"decision_id": "{d1}"}}', h(3), h(3), h(3.5), h(3.5)),
            )
            conn.execute(
                "INSERT INTO run_events (run_id, tenant_id, at, step, status, detail) VALUES "
                "(%s, %s, %s, 'pr.opened', 'note', %s::jsonb)",
                (run_id, t, h(3.4), f'{{"text": "PR opened: {URL}"}}'),
            )
            conn.execute(
                "INSERT INTO runs (id, tenant_id, project, kind, subject, title, state, "
                "created_at, started_at, finished_at, updated_at) VALUES (%s, %s, 'go-tally', "
                "'merge', %s::jsonb, 'm', 'succeeded', %s, %s, %s, %s)",
                (str(uuid.uuid4()), t, f'{{"pr_url": "{URL}"}}', h(5), h(5), h(6), h(6)),
            )
        got = read_receipts(t, since=T0 - timedelta(days=1))
        assert [d.decision_id for d in got["decisions"]] == [d1]  # never the other tenant's
        (o,) = order_stages(got["decisions"], got["runs"], got["merges"], got["deploys"])
        assert o.seconds["review"] == (6 - 3.4) * 3600 and o.prs == [URL]
    finally:
        mp.undo()
        with psycopg.connect(db, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def test_cli_lists_stages() -> None:
    from typer.testing import CliRunner

    from minions.__main__ import app

    out = CliRunner().invoke(app, ["throughput", "--help"])
    assert out.exit_code == 0 and "stages" in out.output
