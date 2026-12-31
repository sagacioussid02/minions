"""Use PR 5's actual lifecycle with in-memory, non-billable pilot evidence."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from minions.sprint_delivery.approved_report import approved_report
from minions.sprint_delivery.kpis import Evidence, Merge, Scope
from minions.sprint_delivery.policy import FEATURE_FLAG, TENANT_ALLOWLIST
from minions.sprints.lifecycle import InMemorySprintStore, SprintLifecycle

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "bbbbbbbb-0000-0000-0000-000000000002"
START = datetime(2026, 12, 20, tzinfo=UTC)
END = START + timedelta(hours=24)
PROJECT = "trailhead-notes"


def _targets() -> dict:
    return {
        "work": [["test-recovery", "bug"]],
        "method": "retry reproducer",
        "baseline": "0",
        "target": "1",
        "direction": "at_least",
        "delivery_ratio": "1",
        "next_draft_within": 600,
        "cap": "2",
        "followup_within": 172800,
        "exceptions": [
            ["feature", "test fixture already has the necessary feature"],
            ["bug", "one known bug in this fixture"],
            ["devops", "no applicable DevOps change"],
            ["docs", "no documentation changes needed"],
        ],
    }


@pytest.fixture
def pilot(monkeypatch):
    monkeypatch.setenv(FEATURE_FLAG, "1")
    monkeypatch.setenv(TENANT_ALLOWLIST, f"{TENANT},{OTHER}")
    return SprintLifecycle(InMemorySprintStore())


def _draft(lifecycle, *, ordinal=1, targets=None):
    start = START + timedelta(days=ordinal - 1)
    return lifecycle.create_draft(
        tenant_id=TENANT,
        project_key=PROJECT,
        idempotency_key=f"{TENANT}:{PROJECT}:{start.isoformat()}",
        window_start=start,
        window_end=start + timedelta(days=1),
        decision_id=f"d{ordinal}",
        plan={"sprint_delivery_kpis_v1": _targets() if targets is None else targets},
    )


def _report(lifecycle, sprint, *, tenant_id=TENANT, evidence=None):
    return approved_report(
        lifecycle.store,
        tenant_id=tenant_id,
        project_key=PROJECT,
        sprint_id=sprint.sprint_id,
        cutoff=END,
        evidence=evidence
        or Evidence(Scope(tenant_id, PROJECT, str(sprint.sprint_id), START, END, END)),
    )


def test_approved_revision_supplies_targets_and_separate_delivery_evidence(pilot):
    draft, _ = _draft(pilot)
    assert all(r.status == "unverified" for r in _report(pilot, draft).values())
    approved = pilot.approve(draft.sprint_id, revision_id=draft.current_revision_id)
    scope = Scope(TENANT, PROJECT, str(draft.sprint_id), START, END, END)
    evidence = Evidence(
        scope,
        observed_method="retry reproducer",
        observed_baseline=Decimal(0),
        observed_outcome=Decimal(1),
        merges_complete=True,
        merges=(
            Merge(
                work_id="test-recovery",
                pr_id="repo/1",
                merged_at=END - timedelta(minutes=5),
                head="sha",
                author="author",
                review_head="sha",
                reviewer="peer",
                checks_head="sha",
                checks_passed=True,
                accepted_head="sha",
                useful=True,
            ),
        ),
    )
    report = _report(pilot, approved, evidence=evidence)
    assert report["outcome"].status == "met"
    assert report["delivery"].status == "met"
    assert report["quality"].status == "unverified"  # Follow-up not known yet.
    assert report["cost_reliability"].status == "unverified"


def test_scope_and_reapproval_fail_closed(pilot):
    draft, _ = _draft(pilot)
    approved = pilot.approve(draft.sprint_id, revision_id=draft.current_revision_id)
    assert "scope" in _report(pilot, approved, tenant_id=OTHER)["outcome"].reason
    pilot.revise(approved.sprint_id, plan={"sprint_delivery_kpis_v1": _targets()}, reason="change")
    assert "approved revision" in _report(pilot, approved)["outcome"].reason


def test_old_owner_block_does_not_prevent_next_canonical_draft_in_stage_model(pilot):
    first, _ = _draft(pilot)
    pilot.approve(first.sprint_id, revision_id=first.current_revision_id)
    pilot.mark_dispatched(first.sprint_id)
    pilot.set_blocked(first.sprint_id, actor="owner", action="review linked PR")
    second, created = _draft(pilot, ordinal=2)
    again, duplicate = _draft(pilot, ordinal=2)
    assert created and not duplicate and second.sprint_id == again.sprint_id
    assert second.display_number == first.display_number + 1
    assert pilot.store.get(first.sprint_id).blocked["actor"] == "owner"
    assert second.approved_revision_id is None


def test_flag_off_never_reads_store(monkeypatch):
    monkeypatch.delenv(FEATURE_FLAG, raising=False)
    lifecycle = SprintLifecycle(InMemorySprintStore())
    draft, _ = _draft(lifecycle)

    def unexpected(_):
        pytest.fail("flag-off must not touch the canonical store")

    monkeypatch.setattr(lifecycle.store, "get", unexpected)
    assert "disabled" in _report(lifecycle, draft)["outcome"].reason
