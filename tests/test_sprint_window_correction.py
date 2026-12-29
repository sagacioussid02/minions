"""Sprint window correction: re-judge a close on its approval-time window.

The thirteen sprints that closed on a window frozen from the plan's
creation time keep their original records. A correction re-judges each on
the window that starts at approval and is stored beside the originals.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.task import Task
from minions.sprint_audit.close_pass import (
    FROZEN_CADENCE_KEY,
    FROZEN_END_KEY,
    FROZEN_START_KEY,
)
from minions.sprint_audit.rules import PrFile
from minions.sprint_audit.window_correction import (
    RULES_VERSION,
    CorrectionPr,
    correction_id,
    correction_job_key,
    plan_correction,
    plan_corrections,
    rejudge,
)
from minions.window_corrections.apply import build_correction, store_correction
from minions.window_corrections.store import WindowCorrectionStore

T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
CREATED = datetime(2026, 12, 16, 3, 0, tzinfo=UTC)
APPROVED = CREATED + timedelta(hours=16, minutes=53)  # hello-minions Sprint 24's gap


def decision(
    *,
    n: int = 24,
    status: DecisionStatus = DecisionStatus.EXECUTED,
    approved: datetime | None = APPROVED,
    frozen_from: datetime | None = CREATED,
    hours: int = 1,
) -> Decision:
    d = Decision(
        type=DecisionType.FEATURE, project="hello-minions", title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=status, sprint_number=n, tenant_id=T,
        proposer_role="manager", proposer_agent_id="manager@hello", created_at=CREATED,
        resolved_at=approved,
    )  # fmt: skip
    if frozen_from is not None:
        d.__pydantic_extra__ = {
            FROZEN_START_KEY: frozen_from.isoformat(),
            FROZEN_END_KEY: (frozen_from + timedelta(hours=hours)).isoformat(),
            FROZEN_CADENCE_KEY: hours,
        }
    return d


def task(d: Decision, pr: int, category: str = "feature") -> Task:
    return Task(
        decision_id=d.id, project=d.project, category=category, title=f"t{pr}",
        description="d", owner_role="engineer", status="review", pr_number=pr,
        pr_url=f"https://github.com/o/r/pull/{pr}",
    )  # fmt: skip


CODE = ({"filename": "src/app.py", "additions": 30, "deletions": 2, "patch": "+x = 1\n" * 30},)


class FakeGitHub:
    def __init__(self, merged: dict[int, bool]) -> None:
        self.merged = merged
        self.calls: list[str] = []

    def get_pull_request(self, n: int) -> Any:
        self.calls.append(f"get:{n}")
        return SimpleNamespace(merged=self.merged.get(n, False))

    def list_pull_request_files(self, n: int, per_page: int = 100) -> list[dict[str, Any]]:
        self.calls.append(f"files:{n}")
        return list(CODE)


# ---- which sprints need a correction --------------------------------------


def test_a_creation_time_window_needs_a_correction() -> None:
    plan = plan_correction(decision())
    assert plan is not None
    assert plan.original.start == CREATED
    assert plan.corrected.start == APPROVED
    # Only the start moves: the frozen length (the cadence) is kept.
    assert plan.corrected.end - plan.corrected.start == timedelta(hours=1)
    assert plan.original_ended_before_approval is True
    assert plan.shift == APPROVED - CREATED


def test_a_window_frozen_at_approval_needs_none() -> None:
    assert plan_correction(decision(frozen_from=APPROVED)) is None
    # A few seconds apart is the same window.
    assert plan_correction(decision(frozen_from=APPROVED - timedelta(seconds=20))) is None


def test_pending_unapproved_or_unfrozen_sprints_need_none() -> None:
    assert plan_correction(decision(status=DecisionStatus.PENDING)) is None
    assert plan_correction(decision(approved=None)) is None
    assert plan_correction(decision(frozen_from=None)) is None


def test_only_closed_sprints_are_corrected() -> None:
    closed_d, open_d = decision(n=24), decision(n=25)
    plans = plan_corrections([open_d, closed_d], closed=lambda d: d.sprint_number == 24)
    assert [p.sprint_number for p in plans] == [24]


def test_identity_and_job_key_are_versioned_and_never_a_close_visit_key() -> None:
    a = correction_id(T, "hello-minions", "d1", RULES_VERSION)
    assert a == correction_id(T, "hello-minions", "d1", RULES_VERSION)
    assert a != correction_id(T, "hello-minions", "d1", "window-from-approval/v2")
    key = correction_job_key(T, "hello-minions", "d1", RULES_VERSION)
    assert ":sprint_close:" not in key
    assert not key.endswith((":midpoint", ":end", ":grace"))


# ---- the re-judge -----------------------------------------------------------


def _pr(plan: Any, n: int, at: datetime | None, merged: bool = True) -> CorrectionPr:
    return CorrectionPr(
        number=n,
        task_id=None,
        merged=merged,
        merged_at=at,
        in_original_window=(plan.original.start <= at < plan.original.end) if at else None,
        in_corrected_window=(plan.corrected.start <= at < plan.corrected.end) if at else None,
    )


def test_a_merge_inside_the_corrected_window_counts_and_one_after_does_not() -> None:
    d = decision()
    plan = plan_correction(d)
    assert plan is not None
    t1, t2 = task(d, 1), task(d, 2)
    files = (PrFile("src/app.py", 30, 2, "+x = 1\n" * 30),)
    prs = [
        CorrectionPr(1, str(t1.id), True, APPROVED + timedelta(minutes=30), False, True, files),
        CorrectionPr(2, str(t2.id), True, APPROVED + timedelta(hours=3), False, False, files),
    ]
    result = rejudge(
        plan,
        tasks=[t1, t2],
        prs=prs,
        runs_by_task={},
        questions=[],
        is_first_sprint=True,
        crew_merging=True,
    )
    rows = {r["pr_number"]: r for r in result.prs}
    assert rows[1]["in_corrected_window"] is True and rows[1]["meaningful"] is True
    assert rows[2]["in_corrected_window"] is False and rows[2]["meaningful"] is None
    # No work order on the tasks: nothing to fail, so the in-window merge counts.
    assert result.floor.merged == 1
    assert result.floor.verdict == "met"
    assert result.audit_verdict in ("valid", "thin")


def test_unknown_merge_time_and_unread_checks_are_named_not_counted() -> None:
    d = decision()
    plan = plan_correction(d)
    assert plan is not None
    t1 = task(d, 1)
    t1.payload = {"work_order": {"checks": [{"kind": "exports", "arg": "X"}]}}
    t2 = task(d, 2)
    files = (PrFile("src/app.py", 30, 2, "+x = 1\n" * 30),)
    prs = [
        CorrectionPr(1, str(t1.id), True, APPROVED + timedelta(minutes=5), False, True, files),
        CorrectionPr(2, str(t2.id), True, None, None, None, files),
    ]
    result = rejudge(
        plan,
        tasks=[t1, t2],
        prs=prs,
        runs_by_task={str(t1.id): SimpleNamespace(work_order_check_results=[])},
        questions=[],
        is_first_sprint=True,
        crew_merging=True,
    )
    assert result.checks_unread == [1]
    assert result.merge_time_unknown == [2]
    assert result.floor.merged == 0
    assert "not counted" in result.summary()


# ---- building and storing the record ---------------------------------------


def test_build_and_store_a_correction_beside_the_originals(tmp_path: Path) -> None:
    d = decision()
    plan = plan_correction(d)
    assert plan is not None
    t1 = task(d, 7)
    runs = {str(t1.id): SimpleNamespace(merged_at=APPROVED + timedelta(minutes=40))}
    gh = FakeGitHub({7: True})
    original_terminal = SimpleNamespace(
        id="term-1", kind="floor", verdict="below_floor", merged=0, target=1,
        basis="merged", cutoff=CREATED + timedelta(hours=1),
    )  # fmt: skip
    original_audit = SimpleNamespace(
        id="audit-1", verdict="invalid", closed_by="window_ended", rules_version="v1"
    )
    result, record = build_correction(
        plan,
        decision=d,
        decisions=[d],
        tasks=[t1],
        runs_by_task=runs,
        gh=gh,
        questions=[],
        original_audit=original_audit,
        original_terminal=original_terminal,
        applied_by="operator:test",
    )
    # GitHub is only read.
    assert gh.calls == ["get:7", "files:7"]
    assert record.corrected["label"] == "corrected"
    assert record.corrected["floor"]["verdict"] == "met"
    assert record.original["terminal"]["verdict"] == "below_floor"
    assert record.original["audit"]["verdict"] == "invalid"
    assert record.original_start == CREATED and record.corrected_start == APPROVED
    store = WindowCorrectionStore(tmp_path / "c.json")
    assert store_correction(store, record) is True
    # A second run under the same rules version keeps the first record.
    _again, record2 = build_correction(
        plan,
        decision=d,
        decisions=[d],
        tasks=[t1],
        runs_by_task=runs,
        gh=FakeGitHub({7: True}),
        questions=[],
        original_audit=original_audit,
        original_terminal=original_terminal,
        applied_by="operator:test",
        now=datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert store_correction(store, record2) is False
    assert len(store.for_decision(T, str(d.id))) == 1
    assert result.floor.verdict == "met"
