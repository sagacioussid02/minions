"""Dossier analysis job (openspec dossier-at-onboarding D1, D6; task 1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from minions.crews.discoverer import DossierVerificationError, RepoReadings
from minions.dossiers.analysis import AnalysisDeps, AnalysisOutcome, run_dossier_analysis
from minions.jobs import Job, JobKind
from minions.jobs.fake import FakeJobStore
from minions.jobs.models import dossier_analysis_key, ritual_key
from minions.models.dossier import DossierDraft, DossierSection, DossierStatus
from minions.models.manifest import Manifest
from minions.scheduled.scheduler import ProjectInput, SchedulerInputs, materialize_jobs
from minions.scheduled.worker import (
    FinalJobError,
    JobBlockedError,
    KindedJobError,
    _failure_kind,
    make_dossier_analysis_handler,
)

TENANT = UUID("aaaaaaaa-0000-0000-0000-000000000001")
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
SHA = "0123456789abcdef0123"


def _manifest() -> Manifest:
    return Manifest.model_validate(
        {
            "name": "Demo App",
            "description": "a demo",
            "source": {"kind": "github", "repo": "acme/demo-app"},
            "weekly_budget_usd": 5,
            "monthly_budget_usd": 20,
            "owner": "owner@example.test",
            "tenant_id": str(TENANT),
        }
    )


def _readings() -> RepoReadings:
    return RepoReadings(
        project="Demo App", root=Path("/nowhere"), commit_sha=SHA, tree_summary="",
        package_files="", ci_files="", infra_files="", readme_excerpt="",
        recent_commits="", high_churn_files="", todo_top_files="",
    )  # fmt: skip


def _draft() -> DossierDraft:
    return DossierDraft(
        project="Demo App",
        commit_sha=SHA,
        markdown="# Dossier",
        sections_present=[DossierSection.ARCHITECTURE, DossierSection.DATA],
    )


class World:
    def __init__(self, **over: Any) -> None:
        self.saved: list[DossierDraft] = []
        self.discovered = 0
        self.jobs = FakeJobStore()
        self.discover_result: Any = over.get("discover", _draft)
        self.tree_error: Exception | None = over.get("tree_error")
        self.budget: str | None = over.get("budget")

    def deps(self) -> AnalysisDeps:
        def resolve(_m: Manifest) -> Path:
            if self.tree_error is not None:
                raise self.tree_error
            return Path("/nowhere")

        def discover(_m: Manifest, _r: RepoReadings) -> DossierDraft | None:
            self.discovered += 1
            r = self.discover_result
            if isinstance(r, Exception):
                raise r
            return r() if callable(r) else r

        def save(d: DossierDraft) -> DossierDraft:
            self.saved.append(d)
            return d

        return AnalysisDeps(
            resolve_tree=resolve,
            collect_readings=lambda _m, _root: _readings(),
            discover=discover,
            save_draft=save,
            over_budget=lambda _m: self.budget,
            jobs=self.jobs,
            clock=lambda: NOW,
        )

    def queued(self) -> list[tuple[str, str | None]]:
        return sorted((j.kind.value, j.dedupe_key) for j in self.jobs.all())

    def run(self, *, final: bool = False, dry_run: bool = False) -> AnalysisOutcome:
        return run_dossier_analysis(
            _manifest(),
            tenant_id=TENANT,
            project="demo-app",
            deps=self.deps(),
            final_attempt=final,
            dry_run=dry_run,
        )


NEXT = sorted(
    [
        ("scrum", ritual_key(TENANT, "demo-app", JobKind.SCRUM)),
        ("weekly_planning", ritual_key(TENANT, "demo-app", JobKind.WEEKLY_PLANNING)),
    ]
)


def test_a_drafted_dossier_is_stored_then_planning_and_scrum_are_queued() -> None:
    w = World()
    out = w.run()
    assert out.status == "drafted"
    assert [d.status for d in w.saved] == [DossierStatus.DRAFTED]
    assert out.draft_id == str(w.saved[0].id)
    # Same dedupe keys onboarding uses, so nothing is queued twice.
    assert w.queued() == NEXT
    assert out.queued == ("weekly_planning", "scrum")
    assert "2 sections" in out.line()


def test_queueing_again_keeps_the_active_jobs() -> None:
    w = World()
    w.run()
    w.run()
    assert w.queued() == NEXT


def test_a_grounding_failure_stores_the_draft_rejected_with_its_log_and_still_queues() -> None:
    bad = _draft()
    w = World(discover=DossierVerificationError("section data cites missing file x.py", draft=bad))
    out = w.run()
    assert out.status == "grounding"
    (stored,) = w.saved
    assert stored.status == DossierStatus.REJECTED
    assert stored.verifier_log == "section data cites missing file x.py"
    assert out.draft_id == str(bad.id)
    assert w.queued() == NEXT


def test_over_budget_spends_nothing_and_still_queues() -> None:
    w = World(budget="over the monthly budget (120% of $20.00)")
    out = w.run()
    assert out.status == "budget"
    assert "monthly budget" in out.detail
    assert w.discovered == 0 and w.saved == []
    assert w.queued() == NEXT


@pytest.mark.parametrize(
    "world",
    [
        {"tree_error": RuntimeError("clone failed: 502")},
        {"discover": RuntimeError("model returned no JSON")},
        {"discover": None},
    ],
)
def test_machinery_retries_without_queueing_until_the_last_attempt(world: dict[str, Any]) -> None:
    w = World(**world)
    out = w.run(final=False)
    assert out.status == "machinery"
    assert w.queued() == [] and w.saved == []

    last = World(**world).run(final=True)
    assert last.status == "machinery"
    assert last.queued == ("weekly_planning", "scrum")


def test_a_dry_run_reads_the_repo_and_does_nothing_else() -> None:
    w = World()
    out = w.run(dry_run=True)
    assert out.status == "dry_run"
    assert SHA[:12] in out.detail
    assert w.discovered == 0 and w.saved == [] and w.queued() == []


# ---- the worker handler ------------------------------------------------------


def _job(**over: Any) -> Job:
    base: dict[str, Any] = {
        "tenant_id": TENANT,
        "project": "demo-app",
        "kind": JobKind.DOSSIER_ANALYSIS,
        "run_at": NOW,
    }
    base.update(over)
    return Job(**base)


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        ("drafted", None, None),
        ("dry_run", None, None),
        ("machinery", KindedJobError, "machinery"),
        ("budget", FinalJobError, "policy"),
        ("grounding", FinalJobError, "work"),
    ],
)
def test_the_handler_turns_each_outcome_into_the_jobs_result(
    status: str, error: type[Exception] | None, kind: str | None
) -> None:
    handle = make_dossier_analysis_handler(
        run=lambda _j: AnalysisOutcome(status, "detail")  # type: ignore[arg-type]
    )
    if error is None:
        assert handle(_job()) == f"dossier analysis {status}: detail"
        return
    with pytest.raises(error) as info:
        handle(_job())
    assert _failure_kind(info.value) == kind
    # Grounding and budget end the job now; machinery retries with backoff.
    assert isinstance(info.value, JobBlockedError) == (status != "machinery")


# ---- the scheduler backstop --------------------------------------------------


def _project(**over: Any) -> ProjectInput:
    base: dict[str, Any] = {
        "tenant_id": TENANT,
        "project": "demo-app",
        "created_at": NOW - timedelta(days=3),
    }
    base.update(over)
    return ProjectInput(**base)


def _analysis_jobs(store: FakeJobStore) -> list[Job]:
    return [j for j in store.all() if j.kind == JobKind.DOSSIER_ANALYSIS]


def test_the_backstop_queues_an_analysis_for_a_project_with_no_dossier() -> None:
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(projects=[_project(has_dossier=False)]), NOW)
    (job,) = _analysis_jobs(store)
    assert job.run_at == NOW
    assert job.dedupe_key == dossier_analysis_key(TENANT, "demo-app")

    # Idempotent.
    materialize_jobs(store, SchedulerInputs(projects=[_project(has_dossier=False)]), NOW)
    assert len(_analysis_jobs(store)) == 1


def test_the_backstop_waits_while_a_new_projects_owner_is_still_choosing() -> None:
    store = FakeJobStore()
    fresh = _project(has_dossier=False, created_at=NOW - timedelta(minutes=10))
    materialize_jobs(store, SchedulerInputs(projects=[fresh]), NOW)
    assert _analysis_jobs(store) == []
    materialize_jobs(store, SchedulerInputs(projects=[fresh]), NOW + timedelta(hours=1))
    assert len(_analysis_jobs(store)) == 1


def test_the_backstop_leaves_projects_with_a_dossier_alone() -> None:
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(projects=[_project()]), NOW)
    assert _analysis_jobs(store) == []


def test_the_backstop_does_not_repeat_a_finished_analysis() -> None:
    store = FakeJobStore()
    inputs = SchedulerInputs(projects=[_project(has_dossier=False)])
    materialize_jobs(store, inputs, NOW)
    (job,) = _analysis_jobs(store)
    store.claim_due(worker_id="w", now=NOW, limit=10)
    store.complete(job.id, now=NOW)
    materialize_jobs(store, inputs, NOW + timedelta(hours=1))
    assert len(_analysis_jobs(store)) == 1


def test_the_backstop_keeps_onboardings_own_analysis() -> None:
    store = FakeJobStore()
    store.enqueue(
        Job(
            tenant_id=TENANT,
            project="demo-app",
            kind=JobKind.DOSSIER_ANALYSIS,
            run_at=NOW,
            dedupe_key=dossier_analysis_key(TENANT, "demo-app", onboarding=True),
        )
    )
    materialize_jobs(store, SchedulerInputs(projects=[_project(has_dossier=False)]), NOW)
    (job,) = _analysis_jobs(store)
    assert job.dedupe_key is not None and job.dedupe_key.endswith(":onboarding")
