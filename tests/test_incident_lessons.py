"""Fix PRs and lessons (self-healing-ops D6, D7): a PR that says it fixes an
incident's issue is linked; a fixed incident leaves one lesson per role; a
regression names the fix that didn't hold and its lesson."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from minions.incidents.diagnosis_store import DiagnosisRecord, InMemoryDiagnosisStore
from minions.incidents.issue import FixRef, GitHubIssueTracker, closing_refs, publish
from minions.incidents.lessons import lesson_fact, lesson_text, record_lessons
from minions.incidents.models import Impact, Incident
from minions.incidents.signals import JobRow
from minions.incidents.store import InMemoryIncidentStore
from minions.incidents.sweep import run_incident_sweep
from minions.models.learning import AgentLearningRecord

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"
KNOWN = ["demo-site", "acme-labs/demo-site", "owner@acme-labs.dev"]


class Lessons:
    def __init__(self) -> None:
        self.rows: dict[str, AgentLearningRecord] = {}

    def save(self, record: AgentLearningRecord) -> AgentLearningRecord:
        self.rows[str(record.id)] = record
        return record

    def get(self, record_id: UUID | str) -> AgentLearningRecord | None:
        return self.rows.get(str(record_id))


class Tracker:
    def __init__(self, refs: dict[int, FixRef] | None = None) -> None:
        self.refs = refs or {}
        self.asked: list[tuple[list[int], datetime]] = []

    def find_incident_issue(self, incident_id: str) -> int | None:
        return None

    def create_issue(self, *, title: str, body: str, labels: list[str]) -> int:
        return 99

    def comment(self, number: int, body: str) -> None:
        pass

    def update(self, number: int, *, state: str, labels: list[str]) -> None:
        pass

    def fixing_prs(self, issues: list[int], since: datetime) -> dict[int, FixRef]:
        self.asked.append((issues, since))
        return {n: r for n, r in self.refs.items() if n in issues}


def _incident(**over: Any) -> Incident:
    first = datetime(2026, 12, 10, 4, 36, tzinfo=UTC)
    inc = Incident(
        signature="01fd74ff97e6",
        summary="project <name> not found in tenant manifests",
        severity="high",
        first_seen=first,
        last_seen=first + timedelta(hours=14),
        issue_number=12,
    )
    inc.impacts.append(Impact(TENANT, "demo-site", "scrum", ["j1"], "raw", first, inc.last_seen))
    for k, v in over.items():
        setattr(inc, k, v)
    return inc


# --- linking -----------------------------------------------------------------


def test_closing_keywords_are_githubs() -> None:
    body = "Fixes #12, closes: #13 and Resolved #14. Not #15, nor fix#16, nor 'refs #17'."
    assert closing_refs(body) == {12, 13, 14}
    assert closing_refs("") == set()


def test_an_open_fix_pr_proposes_a_fix_and_a_merged_one_records_it() -> None:
    store, inc = InMemoryIncidentStore(), _incident()
    report = publish([inc], Tracker({12: FixRef(270, merged=False)}), NOW, KNOWN, store.save)
    assert inc.status == "fix_proposed" and inc.fix_pr is None
    assert report.fixes == [270]

    publish([inc], Tracker({12: FixRef(270, merged=True)}), NOW, KNOWN, store.save)
    assert inc.fix_pr == "#270" and inc.status == "fix_proposed"
    assert store.all()[0].fix_pr == "#270"


def test_linking_only_asks_about_unresolved_unfixed_incidents_with_issues() -> None:
    tracker = Tracker()
    done = _incident(status="resolved")
    fixed = _incident(fix_pr="#1")
    no_issue = _incident(issue_number=None)
    waiting = _incident(issue_number=7)
    publish([done, fixed, no_issue, waiting], tracker, NOW, KNOWN, InMemoryIncidentStore().save)
    assert tracker.asked == [([7], waiting.first_seen)]


def test_github_tracker_prefers_a_merged_pr_and_ignores_closed_unmerged() -> None:
    class FakeGh:
        def list_recent_pull_requests(self, *, since: datetime) -> list[dict[str, Any]]:
            return [
                {"number": 281, "body": "Fixes #12", "state": "closed", "merged": False},
                {"number": 280, "body": "Fixes #12", "state": "open", "merged": False},
                {"number": 279, "body": "Closes #12", "state": "closed", "merged": True},
                {"number": 278, "body": "Fixes #40", "state": "open", "merged": False},
            ]

    tracker = GitHubIssueTracker.__new__(GitHubIssueTracker)
    tracker._gh = FakeGh()  # type: ignore[assignment]
    assert tracker.fixing_prs([12], NOW) == {12: FixRef(279, merged=True)}


# --- lessons -----------------------------------------------------------------


def _diagnosed(inc: Incident, **result: object) -> InMemoryDiagnosisStore:
    store = InMemoryDiagnosisStore()
    store.finish(DiagnosisRecord(str(inc.id), "done", NOW, attempts=1, result=dict(result)))
    return store


def test_a_fixed_incident_leaves_one_risk_lesson_per_role() -> None:
    inc = _incident(status="resolved", resolution="fixed", fix_pr="#270", resolved_at=NOW)
    diagnoses = _diagnosed(
        inc,
        cause="demo-site's manifest held production_url_seen_at as Postgres text.",
        test="tests/test_manifest.py: a text timestamp round-trips through DeployConfig.",
    )
    lessons, store = Lessons(), InMemoryIncidentStore()
    written = record_lessons(
        [inc], diagnoses=diagnoses, lessons=lessons, known=KNOWN, now=NOW, save=store.save
    )
    assert len(written) == 1 and inc.lesson_id == written[0]
    rows = list(lessons.rows.values())
    assert sorted(r.role for r in rows) == ["engineer", "principal_engineer"]
    for r in rows:
        assert (r.kind, r.confidence, r.project) == ("risk", "high", "minions-platform")
        assert r.source_type == "incident" and r.source_id == str(inc.id)
        assert "Fixed in #270" in r.fact
        assert "Guard: tests/test_manifest.py" in r.fact
        assert "demo-site" not in r.fact  # agents on other projects read it
    # Idempotent: the incident has its lesson now.
    again = record_lessons(
        [inc], diagnoses=diagnoses, lessons=lessons, known=KNOWN, now=NOW, save=store.save
    )
    assert again == [] and len(lessons.rows) == 2


def test_no_lesson_for_an_incident_that_just_stopped_or_is_still_open() -> None:
    lessons = Lessons()
    stopped = _incident(status="resolved", resolution="stopped_occurring", resolved_at=NOW)
    open_ = _incident(fix_pr="#270")
    record_lessons(
        [stopped, open_],
        diagnoses=InMemoryDiagnosisStore(),
        lessons=lessons,
        known=KNOWN,
        now=NOW,
        save=lambda _i: None,
    )
    assert lessons.rows == {}


def test_without_a_diagnosis_the_lesson_still_says_what_failed() -> None:
    inc = _incident(status="resolved", resolution="fixed", fix_pr="#270")
    fact = lesson_fact(inc, {}, KNOWN)
    assert "jobs failed with: project <name> not found in tenant manifests" in fact
    assert "Guard: a regression test that reproduces this failure" in fact


# --- regression after a fix ----------------------------------------------------


def _row(n: int, at: datetime) -> JobRow:
    return JobRow(
        id=f"00000000-0000-0000-0000-{n:012d}",
        tenant_id=TENANT,
        project="demo-site",
        kind="scrum",
        status="dead",
        attempts=3,
        last_error="project 'demo-site' not found in tenant manifests",
        at=at,
    )


def test_a_regression_names_the_fix_and_its_lesson_and_forgets_them() -> None:
    t0 = datetime(2026, 12, 10, 4, 36, tzinfo=UTC)
    store, lessons, emails = InMemoryIncidentStore(), Lessons(), []
    first = [_row(1, t0), _row(2, t0 + timedelta(minutes=5)), _row(3, t0 + timedelta(minutes=10))]

    def sweep(rows: list[JobRow], now: datetime) -> None:
        run_incident_sweep(
            rows=rows,
            store=store,
            now=now,
            notify=lambda s, b: emails.append((s, b)),
            lesson_for=lesson_text(lessons),
        )

    sweep(first, t0 + timedelta(hours=1))
    (inc,) = store.all()
    inc.fix_pr = "#270"
    store.save(inc)
    sweep(first, t0 + timedelta(hours=26))  # resolves as fixed
    (inc,) = store.all()
    assert inc.resolution == "fixed"
    record_lessons(
        [inc],
        diagnoses=InMemoryDiagnosisStore(),
        lessons=lessons,
        known=KNOWN,
        now=t0 + timedelta(hours=26),
        save=store.save,
    )

    again = [*first, _row(4, t0 + timedelta(hours=30))]
    sweep(again, t0 + timedelta(hours=30))
    (inc,) = store.all()
    subject, body = emails[-1]
    assert subject.startswith("Incident REGRESSED (critical)")
    assert f"Incident {inc.id} came back after its fix in #270." in body
    assert "The lesson recorded after that fix: Incident 01fd74ff97e6" in body
    # The fix that didn't hold is no longer this incident's fix.
    assert inc.fix_pr is None and inc.lesson_id is None and inc.resolution is None

    # Quiet again with no new fix: it resolves as stopped, not fixed.
    sweep(again, t0 + timedelta(hours=55))
    assert store.all()[0].resolution == "stopped_occurring"


def test_a_critical_incident_that_stopped_on_its_own_says_no_fix() -> None:
    from minions.incidents.sweep import compose_operator_email

    inc = _incident(severity="critical", regression=True, previous_resolution="stopped_occurring")
    _, body = compose_operator_email(inc, "incident_regressed")
    assert "came back; no fix was ever merged for it" in body
