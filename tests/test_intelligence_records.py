"""beta-project-intelligence task 1: records and the starting snapshot (I-2).

Store rules run on JSON and Postgres; the migration and the one-transaction
snapshot commit run on Postgres when ``MINIONS_TEST_DATABASE_URL`` points at a
scratch database (skipped otherwise). Tests name the spec scenarios they cover.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from minions.intelligence.model import Baseline, Fact, Score
from minions.intelligence.store import IntegrityError, IntelligenceStore, IntelligenceStoreLike

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
OTHER_P = "1a2b3c4d-5b1c-4c9e-9b8e-6a1f4c7d2e10"
SHA = "a" * 40
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


def baseline(version: int = 1, generation: int = 1, **kw: Any) -> Baseline:
    base: dict[str, Any] = {
        "tenant_id": T, "project_id": P, "generation": generation, "version": version,
        "repo_sha": SHA, "input_fingerprint": f"fp{version}", "disposition": "verified",
    }  # fmt: skip
    base.update(kw)
    return Baseline(**base)


def fact(b: Baseline, subject: str = "ci", **kw: Any) -> Fact:
    base: dict[str, Any] = {
        "tenant_id": b.tenant_id, "project_id": b.project_id, "generation": b.generation,
        "baseline_id": b.id, "domain": "devops", "subject": subject, "value": True,
        "classification": "observed", "kind": "corroborated", "evidence_type": "check_run",
        "source_revision": SHA, "observed_at": NOW,
    }  # fmt: skip
    base.update(kw)
    return Fact(**base)


def _bootstrap(conn: Any) -> None:
    for t in (
        "project_intelligence_score_support", "project_intelligence_scores",
        "project_intelligence_adjudications", "project_intelligence_facts",
        "project_intelligence_current", "project_intelligence_baselines",
        "startup_operations", "project_startup", "project_baselines", "project_summaries",
        "project_directions", "tenant_projects",
    ):  # fmt: skip
        conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
    conn.execute("CREATE TABLE IF NOT EXISTS jobs (kind TEXT)")
    conn.execute(
        "CREATE TABLE tenant_projects (tenant_id UUID NOT NULL, project TEXT NOT NULL, "
        "manifest_json JSONB NOT NULL DEFAULT '{}'::jsonb, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (tenant_id, project))"
    )
    conn.execute((MIGRATIONS / "0045_project_direction.sql").read_text())
    conn.execute(
        "INSERT INTO tenant_projects (tenant_id, project) VALUES (%s, 'go-tally'), (%s, 'old')",
        (T, T),
    )
    # A populated 0045 snapshot from before this change.
    conn.execute(
        "INSERT INTO project_baselines (tenant_id, project, source, head_sha, facts) "
        "VALUES (%s, 'old', 'onboarding', 'abc', '{\"has_ci\": true}'::jsonb)",
        (T,),
    )
    for m in ("0063_beta_startup_identity.sql", "0064_startup_records.sql",
              "0065_project_intelligence.sql", "0065_project_intelligence.sql"):  # fmt: skip
        conn.execute((MIGRATIONS / m).read_text())
    conn.execute("UPDATE tenant_projects SET project_id = %s WHERE project = 'go-tally'", (P,))
    conn.execute("UPDATE tenant_projects SET project_id = %s WHERE project = 'old'", (OTHER_P,))


@pytest.fixture(params=["json", "postgres"])
def store(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[IntelligenceStoreLike]:
    if request.param == "json":
        yield IntelligenceStore(tmp_path / "intel.json")
        return
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        _bootstrap(conn)
    yield PostgresIntelligenceStore()


# ---- model rules ------------------------------------------------------------------


def test_a_source_statement_is_never_observed() -> None:
    """Scenario: Claim without corroboration."""
    b = baseline()
    with pytest.raises(ValidationError):
        fact(b, kind="source_statement", classification="observed")
    assert fact(b, kind="source_statement", classification="inferred").kind == "source_statement"


def test_unknown_and_na_carry_no_score() -> None:
    b = baseline()
    with pytest.raises(ValidationError):
        Score(tenant_id=T, project_id=P, generation=1, baseline_id=b.id, rubric_version="r1",
              dimension="code", state="unknown", score=0)  # fmt: skip
    ok = Score(tenant_id=T, project_id=P, generation=1, baseline_id=b.id, rubric_version="r1",
               dimension="infrastructure", state="n/a", rationale="a CLI has no endpoint")  # fmt: skip
    assert ok.score is None


# ---- store rules (JSON and Postgres) ------------------------------------------------


def test_a_version_is_written_once_and_read_back_unchanged(store: IntelligenceStoreLike) -> None:
    """Scenario: Historical read."""
    b1 = baseline(1)
    f1 = fact(b1)
    s1 = Score(tenant_id=T, project_id=P, generation=1, baseline_id=b1.id, rubric_version="r1",
               dimension="devops", state="scored", score=2, supporting_fact_ids=[f1.id])  # fmt: skip
    store.insert_version(b1, [f1], [s1])
    assert store.promote(b1, expected_baseline_id=None)
    b2 = baseline(2, input_fingerprint="fp2")
    store.insert_version(b2, [fact(b2, value=False, classification="contested")])
    assert store.promote(b2, expected_baseline_id=b1.id)
    got = store.get_version(b1.id)
    assert got is not None
    old, facts, scores = got
    assert old.version == 1 and [f.value for f in facts] == [True]
    assert scores[0].supporting_fact_ids == [f1.id]
    first = store.first_version(T, P, 1)
    assert first is not None and first.id == b1.id
    with pytest.raises(IntegrityError):
        store.insert_version(baseline(2, input_fingerprint="again"))


def test_a_late_worker_cannot_replace_a_newer_current(store: IntelligenceStoreLike) -> None:
    """Scenario: Same-SHA refresh and a late worker."""
    if not isinstance(store, IntelligenceStore):
        pytest.skip("covered on Postgres by the commit test")
    b1, b2, b3 = baseline(1), baseline(2), baseline(3)
    for b in (b1, b2, b3):
        store.insert_version(b)
    assert store.promote(b1, expected_baseline_id=None)
    assert store.promote(b3, expected_baseline_id=b1.id)
    # The worker that built version 2 still believes version 1 is current.
    assert store.promote(b2, expected_baseline_id=b1.id) is False
    cur = store.current(T, P, 1)
    assert cur is not None and cur.version == 3


def test_a_failed_version_is_never_promoted(store: IntelligenceStoreLike) -> None:
    """Scenario: Failed analysis."""
    if not isinstance(store, IntelligenceStore):
        pytest.skip("covered on Postgres by the commit test")
    bad = baseline(1, disposition="failed", disposition_reasons=["verifier rejected"])
    store.insert_version(bad)
    assert store.promote(bad, expected_baseline_id=None) is False
    assert store.current(T, P, 1) is None


def test_rows_outside_the_baselines_scope_are_refused(store: IntelligenceStoreLike) -> None:
    """Scenario: Cross-tenant ID (store side)."""
    b = baseline()
    stray = fact(b).model_copy(update={"project_id": OTHER_P})
    with pytest.raises(IntegrityError):
        store.insert_version(b, [stray])
    unrelated = Score(tenant_id=T, project_id=P, generation=1, baseline_id=b.id,
                      rubric_version="r1", dimension="code", state="scored", score=1,
                      supporting_fact_ids=["00000000-0000-4000-8000-000000000000"])  # fmt: skip
    with pytest.raises(IntegrityError):
        store.insert_version(b, [fact(b)], [unrelated])


# ---- Postgres: migration and the one-transaction commit -------------------------------


@pytest.fixture
def pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        _bootstrap(conn)
        yield conn


def _manifest() -> Any:
    return SimpleNamespace(name="go-tally", stage=None, tenant_id=T)


def _profile() -> Any:
    return SimpleNamespace(
        languages={"go": 3}, package_files=[], ci_files=[".github/workflows/ci.yml"],
        has_ci=True, has_tests=True, has_readme=True, open_issues=[], github_facts=True,
        recent_commits=[SimpleNamespace(sha=SHA)],
    )  # fmt: skip


def test_the_starting_snapshot_and_its_readers_are_unchanged(pg: Any) -> None:
    """Scenario: Starting snapshot preserved."""
    rows = pg.execute(
        "SELECT tenant_id, project, source, head_sha, facts FROM project_baselines "
        "WHERE tenant_id = %s AND project = 'old'",
        (T,),
    ).fetchall()
    assert len(rows) == 1 and rows[0][3] == "abc" and rows[0][4] == {"has_ci": True}


def test_fresh_signup_commits_snapshot_and_first_baseline_together(pg: Any) -> None:
    """Scenario: Fresh signup with no snapshot."""
    import psycopg

    from minions.baseline.store_postgres import PostgresBaselineStore
    from minions.intelligence.commit import commit_first_baseline
    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    intel = PostgresIntelligenceStore()
    b = baseline(1)
    assert TEST_DB is not None
    with psycopg.connect(TEST_DB) as conn:
        linked = commit_first_baseline(
            conn, intelligence=intel, snapshots=PostgresBaselineStore(), manifest=_manifest(),
            profile=_profile(), baseline=b, facts=[fact(b)],
        )  # fmt: skip
        conn.commit()
    snap = PostgresBaselineStore().get(T, "go-tally")
    assert snap is not None and snap.generation == 1 and snap.head_sha == SHA
    assert snap.project_id == P
    cur = intel.current(T, P, 1)
    assert cur is not None and cur.baseline_id == linked.id
    got = intel.get_version(linked.id)
    assert got is not None and got[0].snapshot_project == "go-tally"


def test_a_failed_snapshot_write_rolls_the_baseline_back(pg: Any) -> None:
    """Scenario: Snapshot write fails."""
    import psycopg

    from minions.intelligence.commit import commit_first_baseline
    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    class BrokenSnapshots:
        def get(self, *_a: Any, **_k: Any) -> None:
            return None

        def save_if_absent(self, *_a: Any, **_k: Any) -> bool:
            raise RuntimeError("disk full")

    intel = PostgresIntelligenceStore()
    b = baseline(1)
    assert TEST_DB is not None
    with psycopg.connect(TEST_DB) as conn, pytest.raises(RuntimeError, match="disk full"):
        commit_first_baseline(
            conn, intelligence=intel, snapshots=BrokenSnapshots(), manifest=_manifest(),  # type: ignore[arg-type]
            profile=_profile(), baseline=b, facts=[fact(b)],
        )  # fmt: skip
    assert intel.get_version(b.id) is None
    assert intel.current(T, P, 1) is None


def test_a_replaced_repository_starts_from_its_own_snapshot(pg: Any) -> None:
    """Scenario: Repository replaced."""
    import psycopg

    from minions.baseline.store_postgres import PostgresBaselineStore
    from minions.intelligence.commit import commit_first_baseline
    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    intel, snaps = PostgresIntelligenceStore(), PostgresBaselineStore()
    assert TEST_DB is not None
    b1 = baseline(1, generation=1)
    with psycopg.connect(TEST_DB) as conn:
        commit_first_baseline(conn, intelligence=intel, snapshots=snaps, manifest=_manifest(),
                              profile=_profile(), baseline=b1)  # fmt: skip
        conn.commit()
    pg.execute("UPDATE tenant_projects SET current_generation = 2 WHERE project_id = %s", (P,))
    assert snaps.get(T, "go-tally") is None  # never the old repository's start
    new_sha = "b" * 40
    b2 = baseline(1, generation=2, repo_sha=new_sha)
    profile = _profile()
    profile.recent_commits = [SimpleNamespace(sha=new_sha)]
    with psycopg.connect(TEST_DB) as conn:
        commit_first_baseline(conn, intelligence=intel, snapshots=snaps, manifest=_manifest(),
                              profile=profile, baseline=b2)  # fmt: skip
        conn.commit()
    now = snaps.get(T, "go-tally")
    assert now is not None and (now.generation, now.head_sha) == (2, new_sha)
    old = snaps.get(T, "go-tally", generation=1)
    assert old is not None and old.head_sha == SHA


def test_the_database_refuses_a_fact_from_another_project(pg: Any) -> None:
    """Scenario: Cross-tenant ID (database side): composite keys refuse it."""
    import psycopg

    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    pg.execute(
        "INSERT INTO project_baselines (tenant_id, project, source, generation, facts) "
        "VALUES (%s, 'go-tally', 'onboarding', 1, '{}'::jsonb)",
        (T,),
    )
    b = baseline(1, snapshot_project="go-tally")
    PostgresIntelligenceStore().insert_version(b)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        pg.execute(
            "INSERT INTO project_intelligence_facts (id, baseline_id, tenant_id, project_id, "
            "generation, domain, subject, classification, kind, evidence_type, observed_at) "
            "VALUES (gen_random_uuid(), %s, %s, %s, 1, 'd', 's', 'observed', 'corroborated', "
            "'x', NOW())",
            (b.id, T, OTHER_P),
        )
    with pytest.raises(IntegrityError):
        # A baseline whose snapshot is another generation's.
        PostgresIntelligenceStore().insert_version(
            baseline(2, generation=2, snapshot_project="go-tally")
        )


def test_promotion_is_conditional_on_postgres(pg: Any) -> None:
    """Scenarios: Same-SHA refresh and a late worker; Failed analysis."""
    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    store = PostgresIntelligenceStore()
    b1, b2, b3 = baseline(1), baseline(2), baseline(3)
    for b in (b1, b2, b3):
        store.insert_version(b)
    assert store.promote(b1, expected_baseline_id=None)
    assert store.promote(b1, expected_baseline_id=None) is False
    assert store.promote(b3, expected_baseline_id=b1.id)
    assert store.promote(b2, expected_baseline_id=b1.id) is False
    failed = baseline(4, disposition="failed")
    store.insert_version(failed)
    assert store.promote(failed, expected_baseline_id=b3.id) is False
    cur = store.current(T, P, 1)
    assert cur is not None and cur.version == 3
