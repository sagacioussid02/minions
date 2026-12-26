"""Sprint task, PR, review and merge runs mirrored from engineer run records
(openspec run-records task 3)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    PRReviewerAssignment,
)
from minions.runs.classify import skip_failure_kind
from minions.runs.mirror import (
    MirroredEngineerRunStore,
    pr_run_id,
    pr_target,
    task_run_for,
    task_run_id,
)
from minions.runs.store import RunStore

T = "11111111-1111-1111-1111-111111111111"
URL = "https://github.com/acme/demo/pull/12"


@pytest.fixture
def stores(tmp_path: Path) -> tuple[MirroredEngineerRunStore, RunStore]:
    runs = RunStore(tmp_path / "runs.json")
    return MirroredEngineerRunStore(EngineerRunStore(tmp_path / "eng.json"), runs), runs


def _rec(**kw: Any) -> EngineerRunRecord:
    base: dict[str, Any] = {
        "decision_id": "d1", "task_id": "t1", "project": "demo", "tenant_id": T,
        "completed_at": datetime(2026, 12, 17, tzinfo=UTC), "pr_url": URL, "pr_number": 12,
    }  # fmt: skip
    base.update(kw)
    return EngineerRunRecord.model_validate(base)


def _reviewer(role: str, status: str = "assigned") -> PRReviewerAssignment:
    return PRReviewerAssignment(
        role=role,
        agent_id=f"{role}@demo",
        display_name=role.upper(),
        status=status,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("fields", "state", "kind", "summary"),
    [
        ({"pr_state": "merged"}, "succeeded", None, ""),
        ({"pr_state": "closed"}, "cancelled", None, "closed without merging"),
        ({"escalated_question_id": "q1"}, "waiting", "owner_answer", "Owner's answer on PR #12"),
        ({"owner_must_merge": True}, "waiting", "owner_approval", "Owner merges PR #12"),
        ({"ci_conclusion": "failure"}, "waiting", "ci", "CI failed on PR #12"),
        ({"review_status": "changes_requested", "review_round": 1}, "waiting", "review",
         "Engineer addressing review comments on PR #12 (round 1)"),
        ({"review_status": "crew_approved", "ci_conclusion": "success"}, "waiting", "external",
         "PR #12 approved"),
        ({"review_status": "reviewing", "reviewers": [_reviewer("qa")]}, "waiting", "review",
         "Crew review on PR #12: QA"),
        ({}, "waiting", "ci", "CI on PR #12"),
    ],
)  # fmt: skip
def test_what_a_pr_waits_on(
    fields: dict[str, Any], state: str, kind: str | None, summary: str
) -> None:
    t = pr_target(_rec(**fields))
    assert t.state == state and t.wait_kind == kind
    assert t.summary.startswith(summary)


def test_a_pr_from_open_to_merge(stores: tuple[MirroredEngineerRunStore, RunStore]) -> None:
    eng, runs = stores
    eng.save(
        EngineerResult(decision_id="d1", task_id="t1", pr_url=URL, pr_number=12),
        project="demo", tenant_id=T,
    )  # fmt: skip
    task_id, pr_id = task_run_id(T, "d1", "t1"), pr_run_id(T, URL)
    task, pr = runs.get(T, task_id), runs.get(T, pr_id)
    assert task is not None and pr is not None
    assert pr.parent_id == task_id and pr.state == "waiting" and pr.waiting_on.kind == "ci"  # type: ignore[union-attr]
    assert task.waiting_on is not None and task.waiting_on.kind == "run"
    assert task.waiting_on.ref == str(pr_id)

    rec = eng.get("d1")
    assert rec is not None
    rec.review_status = "reviewing"
    rec.ci_conclusion = "success"
    rec.reviewers = [_reviewer("qa"), _reviewer("security")]
    eng.update(rec)
    reviews = runs.children(T, pr_id)
    assert len(reviews) == 2 and all(r.state == "waiting" for r in reviews)

    rec.reviewers = [_reviewer("qa", "approved"), _reviewer("security", "approved")]
    rec.review_status = "crew_approved"
    rec.merge_attempted_at = datetime(2026, 12, 17, 10, tzinfo=UTC)
    rec.pr_state = "merged"
    eng.update(rec)
    kids = {r.kind: r.state for r in runs.children(T, pr_id)}
    assert kids == {"review": "succeeded", "merge": "succeeded"}
    assert runs.get(T, pr_id).state == "succeeded"  # type: ignore[union-attr]
    assert runs.get(T, task_id).state == "succeeded"  # type: ignore[union-attr]


def test_an_unchanged_record_writes_no_new_events(
    stores: tuple[MirroredEngineerRunStore, RunStore],
) -> None:
    eng, runs = stores
    eng.update(_rec(review_status="reviewing", reviewers=[_reviewer("qa")]))
    before = len(runs.events(T, pr_run_id(T, URL)))
    eng.update(_rec(review_status="reviewing", reviewers=[_reviewer("qa")]))
    assert len(runs.events(T, pr_run_id(T, URL))) == before


def test_a_blocked_merge_is_a_policy_failure_and_waits_for_the_owner(
    stores: tuple[MirroredEngineerRunStore, RunStore],
) -> None:
    eng, runs = stores
    eng.update(
        _rec(
            review_status="merge_blocked", merge_blocked_reason="branch protection",
            merge_attempted_at=datetime(2026, 12, 17, 10, tzinfo=UTC),
        )
    )  # fmt: skip
    (merge,) = runs.children(T, pr_run_id(T, URL))
    assert merge.failure is not None and merge.failure.kind == "policy"
    pr = runs.get(T, pr_run_id(T, URL))
    assert pr is not None and pr.waiting_on is not None
    assert pr.waiting_on.summary == "Owner merges PR #12: branch protection"


def test_a_closed_pr_fails_its_task(stores: tuple[MirroredEngineerRunStore, RunStore]) -> None:
    eng, runs = stores
    eng.update(_rec(pr_state="closed"))
    task = runs.get(T, task_run_id(T, "d1", "t1"))
    assert task is not None and task.failure is not None
    assert (task.failure.kind, task.failure.summary) == (
        "work",
        "its PR was closed without merging",
    )


def test_a_skipped_run_fails_its_task_with_a_classified_kind(
    stores: tuple[MirroredEngineerRunStore, RunStore],
) -> None:
    eng, runs = stores
    eng.save(
        EngineerResult(decision_id="d2", skipped=True, skip_reason="could not parse JSON reply"),
        project="demo", tenant_id=T,
    )  # fmt: skip
    task = runs.get(T, task_run_id(T, "d2", None))
    assert task is not None and task.failure is not None and task.failure.kind == "machinery"


@pytest.mark.parametrize(
    ("reason", "kind"),
    [
        ("claim check: PR body says tests pass but they don't run", "policy"),
        ("guardrail: protected path .github/workflows", "policy"),
        ("LLM provider 503 overloaded", "machinery"),
        ("Invalid structured output after retry", "machinery"),
        ("preflight test step failed twice: 3 tests failing", "work"),
    ],
)
def test_skip_reasons_are_classified(reason: str, kind: str) -> None:
    assert skip_failure_kind(reason) == kind


def test_a_dry_run_or_tenantless_record_is_not_mirrored(
    stores: tuple[MirroredEngineerRunStore, RunStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    eng, runs = stores
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    eng.update(_rec(dry_run=True))
    eng.update(_rec(decision_id="d9", tenant_id=None))
    assert runs.live(T) == []


def test_the_task_run_is_opened_before_the_engineer_and_retried_after_a_failure(
    stores: tuple[MirroredEngineerRunStore, RunStore],
) -> None:
    eng, runs = stores
    first = task_run_for(eng, tenant_id=T, project="demo", decision_id="d1", task_id="t1",
                         title="Sprint task: Round half-even")  # fmt: skip
    assert first is not None and first.run.title == "Sprint task: Round half-even"
    first.fail("engineer", "machinery", "TimeoutError: provider")
    again = task_run_for(eng, tenant_id=T, project="demo", decision_id="d1", task_id="t1",
                         title="ignored")  # fmt: skip
    assert again is not None and again.run.state == "running" and again.run.attempts == 2
    assert any(e.status == "retried" for e in runs.events(T, again.id))


def test_a_stripped_repair_record_succeeds_its_task_run_not_resumes_it(
    stores: tuple[MirroredEngineerRunStore, RunStore],
) -> None:
    """The stalled-at-resume leak: a successful in-place repair's row is
    stripped of its PR (mark_in_place_repair), and mirroring that PR-less
    row used to flip its task run back to running — forever."""
    eng, runs = stores
    eng.save(
        EngineerResult(decision_id="d2", task_id="t2", pr_url=URL, pr_number=12),
        project="demo", tenant_id=T,
    )  # fmt: skip
    task_id = task_run_id(T, "d2", "t2")
    task = runs.get(T, task_id)
    assert task is not None and task.state == "waiting"

    rec = eng.get("d2")
    assert rec is not None
    rec.repair_of_decision_id = "d1"
    rec.pr_url = None
    rec.pr_number = None
    eng.update(rec)

    task = runs.get(T, task_id)
    assert task is not None and task.state == "succeeded"
    assert not any(e.status == "resumed" for e in runs.events(T, task_id))


def test_a_pr_less_record_without_a_repair_marker_is_still_running(
    stores: tuple[MirroredEngineerRunStore, RunStore],
) -> None:
    """An ordinary engineer record with no PR yet is work in flight: the
    PR-less → running mapping the repair fix narrowed must keep serving it."""
    eng, runs = stores
    eng.update(_rec(decision_id="d3", task_id="t3", pr_url=None, pr_number=None))
    task = runs.get(T, task_run_id(T, "d3", "t3"))
    assert task is not None and task.state == "running"


def test_mirroring_never_breaks_the_write(tmp_path: Path) -> None:
    class Broken:
        def __getattr__(self, _n: str) -> Any:
            raise RuntimeError("db down")

    eng = MirroredEngineerRunStore(EngineerRunStore(tmp_path / "e.json"), Broken())  # type: ignore[arg-type]
    rec = eng.update(_rec())
    assert rec.decision_id == "d1" and eng.get("d1") is not None
