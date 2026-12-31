"""The public incident issue (self-healing-ops D4): built from the incident
only, never names a customer, files once, comments at most hourly."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from minions.incidents.issue import (
    Published,
    compose_comment,
    compose_issue,
    marker,
    publish,
)
from minions.incidents.models import Impact, Incident
from minions.incidents.store import InMemoryIncidentStore

NOW = datetime(2026, 12, 10, 20, 0, tzinfo=UTC)
TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"
TENANT_2 = "7b2c9e14-6a3d-4f81-b0c2-9e5d1a7f3c28"
KNOWN = [
    "demo-site",
    "Demo Site",
    "acme-labs/demo-site",
    "https://acme-labs.github.io/demo-site/",
    "owner@acme-labs.dev",
]
RAW = (
    "1 of 1 PRs could not be synced: https://github.com/acme-labs/demo-site/pull/3: "
    f"manifest not found for project 'demo-site' under tenant {TENANT}"
)


class FakeTracker:
    def __init__(self) -> None:
        self.issues: dict[int, dict[str, object]] = {}
        self.comments: list[tuple[int, str]] = []
        self.fail_create = False

    def find_incident_issue(self, incident_id: str) -> int | None:
        for n, issue in self.issues.items():
            if marker(incident_id) in str(issue["body"]) and issue["state"] == "open":
                return n
        return None

    def create_issue(self, *, title: str, body: str, labels: list[str]) -> int:
        if self.fail_create:
            raise RuntimeError("github down")
        n = len(self.issues) + 1
        self.issues[n] = {"title": title, "body": body, "labels": labels, "state": "open"}
        return n

    def fixing_prs(self, issues: list[int], since: datetime) -> dict[int, object]:
        return {}

    def comment(self, number: int, body: str) -> None:
        self.comments.append((number, body))

    def update(self, number: int, *, state: str, labels: list[str]) -> None:
        self.issues[number]["state"] = state
        self.issues[number]["labels"] = labels

    def public_text(self) -> str:
        parts = [f"{i['title']}\n{i['body']}\n{i['labels']}" for i in self.issues.values()]
        return "\n".join(parts + [c for _, c in self.comments])


def _incident(
    *,
    summary: str = "project <name> not found in tenant manifests",
    tenants: tuple[str, ...] = (TENANT,),
    severity: str = "high",
) -> Incident:
    inc = Incident(
        id=UUID("3bce2cd1-0000-4440-b6b8-504af6e0e572"),
        signature="01fd74ff97e6",
        summary=summary,
        severity=severity,  # type: ignore[arg-type]
        first_seen=NOW - timedelta(hours=15),
        last_seen=NOW - timedelta(hours=1),
    )
    for n, t in enumerate(tenants):
        inc.impacts.append(
            Impact(
                tenant_id=t,
                project="demo-site",
                kind="pr_sync",
                job_ids=[f"job-{t}-{n}-a", f"job-{t}-{n}-b"],
                sample_error=RAW,
                first_seen=inc.first_seen,
                last_seen=inc.last_seen,
            )
        )
    return inc


def _assert_clean(text: str) -> None:
    lowered = text.lower()
    for ident in [*KNOWN, TENANT, TENANT_2, "acme-labs", "github.com"]:
        assert ident.lower() not in lowered, ident
    assert "https://" not in text


def _run(inc: Incident, tracker: FakeTracker, now: datetime, store: InMemoryIncidentStore):  # type: ignore[no-untyped-def]
    return publish([inc], tracker, now, KNOWN, store.save)


# --- filing ----------------------------------------------------------------


def test_files_one_issue_with_labels_and_no_customer_data() -> None:
    tracker, store, inc = FakeTracker(), InMemoryIncidentStore(), _incident()
    report = _run(inc, tracker, NOW, store)
    assert report.filed == [1]
    issue = tracker.issues[1]
    assert (
        issue["title"] == "Incident: pr_sync failing (project <name> not found in tenant manifests)"
    )
    assert issue["labels"] == ["incident", "minions:incident", "severity:high"]
    body = str(issue["body"])
    assert marker(inc.id) in body
    assert "**Failures:** 2 across 1 workspace" in body
    assert "2026-12-10 05:00 UTC" in body
    assert f"`{inc.id}`" in body
    _assert_clean(tracker.public_text())
    assert inc.issue_number == 1 and store.all() == [inc]


def test_second_sweep_does_not_file_again() -> None:
    tracker, store, inc = FakeTracker(), InMemoryIncidentStore(), _incident()
    _run(inc, tracker, NOW, store)
    _run(inc, tracker, NOW + timedelta(minutes=5), store)
    assert len(tracker.issues) == 1 and tracker.comments == []


def test_lost_issue_number_is_found_by_marker_not_filed_twice() -> None:
    tracker, store, inc = FakeTracker(), InMemoryIncidentStore(), _incident()
    _run(inc, tracker, NOW, store)
    inc.issue_number = None  # the save after create never happened
    report = _run(inc, tracker, NOW + timedelta(minutes=5), store)
    assert report.filed == [] and len(tracker.issues) == 1
    assert inc.issue_number == 1


def test_known_identifiers_in_the_summary_are_replaced() -> None:
    tracker, store = FakeTracker(), InMemoryIncidentStore()
    inc = _incident(summary="push to acme-labs/demo-site failed for owner@acme-labs.dev")
    _run(inc, tracker, NOW, store)
    assert (
        tracker.issues[1]["title"] == "Incident: pr_sync failing (push to <name> failed for <name>)"
    )
    _assert_clean(tracker.public_text())


def test_summary_the_gate_cannot_vouch_for_becomes_a_pointer() -> None:
    tracker, store = FakeTracker(), InMemoryIncidentStore()
    inc = _incident(summary="reviewer @someone-unknown rejected the push")
    _run(inc, tracker, NOW, store)
    issue = tracker.issues[1]
    assert issue["title"] == "Incident: pr_sync failing"
    assert issue["body"] == f"{marker(inc.id)}\nDetails in incident `{inc.id}`.\n"
    assert "someone-unknown" not in tracker.public_text()


def test_unknown_shape_summary_becomes_a_pointer() -> None:
    title, body = compose_issue(_incident(summary="token ghp_abcdefghijklmnopqrstuvwxyz123456"), [])
    assert body.endswith("Details in incident `3bce2cd1-0000-4440-b6b8-504af6e0e572`.\n")
    assert "ghp_" not in title + body


def test_kinds_that_are_not_our_vocabulary_never_appear() -> None:
    inc = _incident()
    inc.impacts[0].kind = "Demo Site sync"
    title, _ = compose_issue(inc, KNOWN)
    assert title.startswith("Incident: jobs failing")


def test_resolved_before_filing_files_nothing() -> None:
    tracker, store, inc = FakeTracker(), InMemoryIncidentStore(), _incident()
    inc.status, inc.resolution, inc.resolved_at = "resolved", "stopped_occurring", NOW
    assert _run(inc, tracker, NOW, store).filed == []
    assert tracker.issues == {}


def test_github_failure_is_retried_next_sweep() -> None:
    tracker, store, inc = FakeTracker(), InMemoryIncidentStore(), _incident()
    tracker.fail_create = True
    report = _run(inc, tracker, NOW, store)
    assert report.failed == [str(inc.id)] and inc.issue_number is None
    tracker.fail_create = False
    assert _run(inc, tracker, NOW + timedelta(minutes=5), store).filed == [1]


# --- comments --------------------------------------------------------------


def test_spreading_comments_once_and_respects_the_hourly_limit() -> None:
    tracker, store, inc = FakeTracker(), InMemoryIncidentStore(), _incident()
    _run(inc, tracker, NOW, store)
    spread = _incident(tenants=(TENANT, TENANT_2), severity="critical")
    inc.impacts, inc.severity = spread.impacts, "critical"
    deferred = _run(inc, tracker, NOW + timedelta(minutes=20), store)
    assert deferred.deferred == [1] and tracker.comments == []
    _run(inc, tracker, NOW + timedelta(hours=1), store)
    assert len(tracker.comments) == 1
    text = tracker.comments[0][1]
    assert "Now affecting 2 workspaces." in text
    assert "Severity is now **critical** (was high)." in text
    assert tracker.issues[1]["labels"] == ["incident", "minions:incident", "severity:critical"]
    _run(inc, tracker, NOW + timedelta(hours=3), store)
    assert len(tracker.comments) == 1  # nothing new, nothing said
    _assert_clean(tracker.public_text())


def test_resolution_comments_and_closes_then_regression_reopens() -> None:
    tracker, store, inc = FakeTracker(), InMemoryIncidentStore(), _incident()
    _run(inc, tracker, NOW, store)
    inc.status, inc.resolution, inc.resolved_at = "resolved", "stopped_occurring", NOW
    _run(inc, tracker, NOW + timedelta(hours=25), store)
    assert tracker.issues[1]["state"] == "closed"
    assert "Resolved: no failures for 24 h. 2 failures in all." in tracker.comments[-1][1]

    inc.status, inc.regression, inc.severity = "open", True, "high"
    _run(inc, tracker, NOW + timedelta(hours=30), store)
    assert tracker.issues[1]["state"] == "open"
    assert "Failing again" in tracker.comments[-1][1]
    assert len(tracker.issues) == 1
    _assert_clean(tracker.public_text())


def test_fixed_resolution_says_so() -> None:
    inc = _incident()
    inc.resolution = "fixed"
    before = Published("high", "open", 1, False)
    after = Published("high", "resolved", 1, False)
    assert "Resolved: a fix merged." in (compose_comment(before, after, inc) or "")


def test_published_snapshot_round_trips() -> None:
    p = Published.of(_incident())
    assert Published.load(p.dump()) == p
    assert Published.load(None) is None


@pytest.mark.parametrize("severity", ["medium", "high", "critical"])
def test_severity_label(severity: str) -> None:
    tracker, store = FakeTracker(), InMemoryIncidentStore()
    _run(_incident(severity=severity), tracker, NOW, store)
    assert f"severity:{severity}" in tracker.issues[1]["labels"]  # type: ignore[operator]


def test_migration_adds_the_issue_columns() -> None:
    from pathlib import Path

    sql = (
        Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0034_incident_issues.sql"
    ).read_text()
    assert "ADD COLUMN IF NOT EXISTS issue_published JSONB" in sql
    assert "ADD COLUMN IF NOT EXISTS issue_updated_at TIMESTAMPTZ" in sql
