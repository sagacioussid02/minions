"""Sprint plans ask the project's settings (project-settings task 4).

``owner_approves`` (the default, and what an unsaved project gets) is
unchanged: every plan waits for the owner. ``within_policy`` runs a plan with
no feature work that stays within budget, and tells the owner.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.scheduled import weekly_planning as wp
from minions.settings.model import Permissions, ProjectSettings
from minions.settings.store import SettingsStore
from tests.test_scheduled import _RecordingNotifier, fake_portfolio  # noqa: F401

FOUNDER = "11111111-1111-1111-1111-111111111111"


def _plan(features: bool) -> StructuredSprintPlan:
    return StructuredSprintPlan(
        goal="Harden the release path",
        features=[PlanItem(title="Add a pricing page")] if features else [],
        bugs=[PlanItem(title="Fix the broken footer link")],
        tech_debt=[PlanItem(title="Split the settings module")],
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    projects_dir: Path,
    settings: ProjectSettings | None,
    *,
    features: bool,
    pending_dossier: bool = False,
) -> tuple[DecisionStore, _RecordingNotifier]:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    real = wp.run_planning_crew

    def crew(m: Any, **kw: Any) -> Any:
        d = real(m, **{**kw, "dry_run": True})
        d.structured_plan = _plan(features)
        return d

    monkeypatch.setattr(wp, "run_planning_crew", crew)
    store = SettingsStore(tmp_path / "settings.json")
    if settings is not None:
        for name in ("alpha", "beta"):
            store.save(FOUNDER, name, settings, by="owner", expected_version=0)
    decisions = DecisionStore(tmp_path / "decisions.json")
    if pending_dossier:
        decisions.save(
            Decision(
                project="alpha",
                type=DecisionType.DOSSIER_MERGE,
                summary="Merge the project dossier",
                rationale="Verified analysis",
                proposer_role="principal_engineer",
                proposer_agent_id="pe@alpha",
            )
        )
    notifier = _RecordingNotifier()
    wp.run_weekly_planning(
        projects_dir=projects_dir, store=decisions, notifier=notifier,
        dry_run=False, api_key="sk-test", projects=["alpha", "beta"],
        settings_store=store,
    )  # fmt: skip
    return decisions, notifier


WITHIN = ProjectSettings(permissions=Permissions(sprint_plans="within_policy"))


def _statuses(decisions: DecisionStore) -> set[DecisionStatus]:
    return {d.status for d in decisions.list_all() if d.project in ("alpha", "beta")}


def test_within_policy_runs_a_plan_without_features(
    fake_portfolio: tuple[Path, Path],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decisions, notifier = _run(tmp_path, monkeypatch, fake_portfolio[0], WITHIN, features=False)
    assert _statuses(decisions) == {DecisionStatus.APPROVED}
    assert notifier.resolutions, "the owner is told the plan ran"
    assert not notifier.approval_requests


def test_within_policy_still_sends_feature_work_to_the_owner(
    fake_portfolio: tuple[Path, Path],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decisions, notifier = _run(tmp_path, monkeypatch, fake_portfolio[0], WITHIN, features=True)
    assert _statuses(decisions) == {DecisionStatus.PENDING}
    assert notifier.approval_requests and not notifier.resolutions


@pytest.mark.parametrize("settings", [None, ProjectSettings()])
def test_owner_approves_is_unchanged(
    fake_portfolio: tuple[Path, Path],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: ProjectSettings | None,
) -> None:
    decisions, notifier = _run(tmp_path, monkeypatch, fake_portfolio[0], settings, features=False)
    assert _statuses(decisions) == {DecisionStatus.PENDING}
    assert notifier.approval_requests and not notifier.resolutions


def test_first_draft_stays_pending_even_within_policy_while_dossier_waits(
    fake_portfolio: tuple[Path, Path],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decisions, notifier = _run(
        tmp_path, monkeypatch, fake_portfolio[0], WITHIN, features=False, pending_dossier=True
    )
    records = decisions.list_all()
    (dossier,) = [d for d in records if d.type is DecisionType.DOSSIER_MERGE]
    (alpha,) = [
        d for d in records if d.project == "alpha" and d.type is not DecisionType.DOSSIER_MERGE
    ]
    (beta,) = [d for d in records if d.project == "beta"]
    assert dossier.status is DecisionStatus.PENDING
    assert alpha.status is DecisionStatus.PENDING
    assert beta.status is DecisionStatus.APPROVED  # another project's policy is unchanged
    assert len(notifier.approval_requests) == len(notifier.resolutions) == 1
