"""``may()`` covers every row of project-settings design D3 (task 2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from minions.settings.model import Consent, IssuePolicy, Permissions, ProjectSettings
from minions.settings.permit import ActionContext, may

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
ACTIVE = Consent.granted(NOW - timedelta(days=1))
EXPIRED = Consent.granted(NOW - timedelta(days=31))
PAUSED = ACTIVE.model_copy(update={"paused": True})


def S(**perm: Any) -> ProjectSettings:
    return ProjectSettings(permissions=Permissions(**perm))


MERGE_ROWS = [
    # (settings, effective risk, allowed, setting, reason contains)
    (None, "low", False, "permissions.merge", "not set up yet"),
    (S(), "low", False, "permissions.merge", "you merge every pull request"),
    (S(merge="crew_low", consent=ACTIVE), "low", True, "permissions.merge", "low risk only"),
    (
        S(merge="crew_low", consent=ACTIVE),
        "medium",
        False,
        "permissions.merge",
        "this pull request is medium risk",
    ),
    (
        S(merge="crew_low_medium", consent=ACTIVE),
        "medium",
        True,
        "permissions.merge",
        "low and medium",
    ),
    (
        S(merge="crew_low_medium", consent=ACTIVE),
        "high",
        False,
        "permissions.merge",
        "always come to you",
    ),
    (
        S(merge="crew_low_medium", consent=ACTIVE),
        None,
        False,
        "permissions.merge",
        "always come to you",
    ),
    (
        S(merge="crew_low_medium", consent=ACTIVE),
        "unknown",
        False,
        "permissions.merge",
        "always come to you",
    ),
    (S(merge="crew_low_medium", consent=None), "low", False, "permissions.consent", "never given"),
    (S(merge="crew_low_medium", consent=EXPIRED), "low", False, "permissions.consent", "ran out"),
    (S(merge="crew_low", consent=PAUSED), "low", False, "permissions.consent", "paused"),
    (S(merge="owner_only", consent=ACTIVE), "low", False, "permissions.merge", "you merge every"),
]


@pytest.mark.parametrize(("settings", "risk", "allowed", "setting", "says"), MERGE_ROWS)
def test_merge(
    settings: ProjectSettings | None, risk: str | None, allowed: bool, setting: str, says: str
) -> None:
    p = may(settings, "merge_pr", ActionContext(effective_risk=risk, now=NOW))
    assert (p.allowed, p.setting) == (allowed, setting)
    assert says.lower() in p.reason.lower()
    assert p.needs == ("none" if allowed else "owner")


PLAN_ROWS = [
    (None, False, True, False, "not set up yet"),
    (S(), False, True, False, "approve every sprint plan"),
    (S(sprint_plans="within_policy"), False, True, True, "within policy"),
    (S(sprint_plans="within_policy"), True, True, False, "feature work"),
    (S(sprint_plans="within_policy"), None, True, False, "feature work"),
    (S(sprint_plans="within_policy"), False, False, False, "over budget"),
    (S(sprint_plans="within_policy"), False, None, False, "over budget"),
]


@pytest.mark.parametrize(("settings", "features", "budget", "allowed", "says"), PLAN_ROWS)
def test_sprint_plan(
    settings: ProjectSettings | None,
    features: bool | None,
    budget: bool | None,
    allowed: bool,
    says: str,
) -> None:
    p = may(
        settings,
        "run_sprint_plan",
        ActionContext(plan_has_features=features, within_budget=budget, now=NOW),
    )
    assert p.allowed is allowed and p.setting == "permissions.sprint_plans"
    assert says.lower() in p.reason.lower()


ISSUES = IssuePolicy.model_validate(
    {
        "auto_approve": [{"cls": "bug", "max_risk": "medium"}, {"cls": "docs"}],
        "never_auto_approve": [{"cls": "billing_change"}],
    }
)
ISSUE_ROWS = [
    ("bug", "low", True, "permissions.issues.auto_approve"),
    ("bug", "medium", True, "permissions.issues.auto_approve"),
    ("bug", "high", False, "permissions.issues"),
    ("docs", "medium", False, "permissions.issues"),
    ("feature", "low", False, "permissions.issues"),
    ("billing_change", "low", False, "permissions.issues.never_auto_approve"),
    # Baseline protected classes win even when a rule would file them.
    ("ci_change", "low", False, "permissions.issues.never_auto_approve"),
    ("", "low", False, "permissions.issues"),
]


@pytest.mark.parametrize(("cls", "risk", "allowed", "setting"), ISSUE_ROWS)
def test_file_issue(cls: str, risk: str, allowed: bool, setting: str) -> None:
    p = may(
        S(issues=ISSUES), "file_issue", ActionContext(issue_class=cls, issue_risk=risk, now=NOW)
    )
    assert (p.allowed, p.setting) == (allowed, setting)


def test_a_never_rule_wins_over_an_auto_rule() -> None:
    both = IssuePolicy.model_validate(
        {
            "auto_approve": [{"cls": "billing_change", "max_risk": "high"}],
            "never_auto_approve": [{"cls": "billing_change"}],
        }
    )
    p = may(
        S(issues=both),
        "file_issue",
        ActionContext(issue_class="billing_change", issue_risk="low", now=NOW),
    )
    assert not p.allowed


def test_a_missing_record_files_no_issue_on_its_own() -> None:
    p = may(None, "file_issue", ActionContext(issue_class="bug", issue_risk="low", now=NOW))
    assert not p.allowed


@pytest.mark.parametrize(
    "settings",
    [None, S(), S(merge="crew_low_medium", consent=ACTIVE, sprint_plans="within_policy")],
)
def test_direction_is_always_the_owners(settings: ProjectSettings | None) -> None:
    p = may(settings, "approve_direction", ActionContext(now=NOW))
    assert (p.allowed, p.needs, p.setting) == (False, "owner", "permissions.direction")


def test_consent_expires_exactly_at_30_days() -> None:
    fresh = Consent.granted(NOW)
    s = S(merge="crew_low", consent=fresh)
    assert may(
        s, "merge_pr", ActionContext(effective_risk="low", now=NOW + timedelta(days=29))
    ).allowed
    assert not may(
        s, "merge_pr", ActionContext(effective_risk="low", now=NOW + timedelta(days=30))
    ).allowed
