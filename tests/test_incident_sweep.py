"""The incident sweep (openspec self-healing-ops D1, D3; chunk 2).

#269 replayed with made-up identifiers of the same shapes. No real customer
identifier belongs in this public repo.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count

from minions.activity import ActivityEntry
from minions.incidents.models import Incident
from minions.incidents.signals import JobRow, detect
from minions.incidents.store import InMemoryIncidentStore
from minions.incidents.sweep import compose_operator_email, run_incident_sweep

A = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"
B = "7b3c9e21-55aa-4f0d-8e12-0a9b8c7d6e5f"
PROJECT = "demo-site"
T0 = datetime(2026, 12, 9, 21, 36, tzinfo=UTC)
_ids = count(1)


def _pr_sync_error(tenant: str = A, project: str = PROJECT) -> str:
    return (
        f"1 of 1 PRs could not be synced: https://github.com/acme-labs/{project}/pull/3: "
        f"manifest not found for project '{project}' under tenant {tenant} "
        "(founder manifests come from projects/*.yaml, tenant ones from tenant_projects)"
    )


def _scrum_error(project: str = PROJECT) -> str:
    return f"project '{project}' not found in tenant manifests"


def row(
    kind: str,
    at: datetime,
    *,
    status: str = "dead",
    attempts: int = 1,
    error: str | None = None,
    tenant: str = A,
    project: str = PROJECT,
) -> JobRow:
    return JobRow(
        id=f"00000000-0000-0000-0000-{next(_ids):012d}",
        tenant_id=tenant,
        project=project,
        kind=kind,
        status=status,
        attempts=attempts,
        last_error=error if status != "succeeded" else None,
        at=at,
    )


class Ops:
    def __init__(self) -> None:
        self.store = InMemoryIncidentStore()
        self.emails: list[tuple[str, str]] = []
        self.activity: list[ActivityEntry] = []

    def sweep(self, rows: list[JobRow], now: datetime, **kw: object):  # type: ignore[no-untyped-def]
        return run_incident_sweep(
            rows=rows,
            store=self.store,
            now=now,
            notify=lambda s, b: self.emails.append((s, b)),
            record=self.activity.append,
            **kw,  # type: ignore[arg-type]
        )

    @property
    def incidents(self) -> list[Incident]:
        return self.store.all()


def _269_rows() -> list[JobRow]:
    return [
        row("pr_sync", T0, status="dead", attempts=3, error=_pr_sync_error()),
        row("scrum", T0 + timedelta(minutes=25), status="dead", attempts=3, error=_scrum_error()),
        row("pr_sync", T0 + timedelta(hours=1, minutes=21), attempts=3, error=_pr_sync_error()),
    ]


# ---- #269 replayed -------------------------------------------------------------


def test_269_opens_one_high_incident_and_one_email() -> None:
    ops = Ops()
    report = ops.sweep(_269_rows(), T0 + timedelta(hours=2))
    (inc,) = ops.incidents
    assert inc.severity == "high"
    assert inc.status == "open"
    assert len(report.opened) == 1
    assert len(ops.emails) == 1
    assert ops.emails[0][0] == "Incident (high): pr_sync, scrum failing"
    assert [e.event for e in ops.activity] == ["incident_opened"]
    assert {i.kind for i in inc.impacts} == {"pr_sync", "scrum"}
    assert len(inc.signatures) == 2  # pr_sync's and scrum's, linked
    assert inc.occurrences == 3


def test_three_failed_attempts_of_one_retrying_job_is_enough() -> None:
    ops = Ops()
    r = row("pr_sync", T0, status="pending", attempts=3, error=_pr_sync_error())
    ops.sweep([r], T0 + timedelta(minutes=5))
    assert len(ops.incidents) == 1


def test_two_failures_are_not_an_incident() -> None:
    ops = Ops()
    ops.sweep([row("pr_sync", T0, attempts=2, error=_pr_sync_error())], T0)
    assert ops.incidents == []


def test_a_success_resets_the_series() -> None:
    rows = [
        row("pr_sync", T0, attempts=2, error=_pr_sync_error()),
        row("pr_sync", T0 + timedelta(minutes=10), status="succeeded"),
        row("pr_sync", T0 + timedelta(minutes=20), attempts=2, error=_pr_sync_error()),
    ]
    assert detect(rows, T0 + timedelta(minutes=30)) == []


def test_three_dead_jobs_in_a_day_count_even_with_successes_between() -> None:
    rows = []
    for h in range(3):
        rows.append(row("scrum", T0 + timedelta(hours=h), error=_scrum_error()))
        rows.append(row("scrum", T0 + timedelta(hours=h, minutes=30), status="succeeded"))
    (f,) = detect(rows, T0 + timedelta(hours=4))
    assert f.signal == "repeating"
    assert len(f.job_ids) == 3


def test_benign_skips_are_not_failures() -> None:
    rows = [row("weekly_planning", T0 + timedelta(hours=h), status="succeeded") for h in range(20)]
    ops = Ops()
    ops.sweep(rows, T0 + timedelta(hours=21))
    assert ops.incidents == []


def test_a_different_error_breaks_the_streak() -> None:
    rows = [
        row("pr_sync", T0, attempts=2, error=_pr_sync_error()),
        row("pr_sync", T0 + timedelta(minutes=5), attempts=1, error="GitHub returned 502"),
    ]
    assert detect(rows, T0 + timedelta(minutes=10)) == []


# ---- spreading, idempotence, linking -------------------------------------------


def test_the_same_failure_in_two_tenants_is_critical_with_one_extra_email() -> None:
    ops = Ops()
    ops.sweep([row("pr_sync", T0, attempts=3, error=_pr_sync_error())], T0)
    assert ops.incidents[0].severity == "high"
    b = row(
        "pr_sync",
        T0 + timedelta(minutes=20),
        attempts=3,
        error=_pr_sync_error(B, "billing-api"),
        tenant=B,
        project="billing-api",
    )
    a = row("pr_sync", T0, attempts=3, error=_pr_sync_error())
    ops.sweep([a, b], T0 + timedelta(minutes=25))
    (inc,) = ops.incidents
    assert inc.severity == "critical"
    assert inc.tenant_count == 2
    assert [s for s, _ in ops.emails][-1].startswith("Incident now CRITICAL")
    assert len(ops.emails) == 2


def test_the_sweep_is_idempotent() -> None:
    ops = Ops()
    rows = _269_rows()
    ops.sweep(rows, T0 + timedelta(hours=2))
    before = ops.incidents
    report = ops.sweep(rows, T0 + timedelta(hours=2, minutes=5))
    assert not report.changed
    assert ops.incidents[0].occurrences == before[0].occurrences
    assert len(ops.emails) == 1
    assert len(ops.activity) == 1


def test_new_failures_update_the_open_incident_without_emailing() -> None:
    ops = Ops()
    rows = _269_rows()
    ops.sweep(rows, T0 + timedelta(hours=2))
    later = row("pr_sync", T0 + timedelta(hours=3), attempts=3, error=_pr_sync_error())
    report = ops.sweep([*rows, later], T0 + timedelta(hours=3))
    assert len(report.updated) == 1
    assert ops.incidents[0].occurrences == 4
    assert ops.incidents[0].last_seen == later.at
    assert len(ops.emails) == 1


def test_an_unrelated_failure_in_another_tenant_opens_its_own_incident() -> None:
    ops = Ops()
    other = row("scrum", T0, attempts=3, error="LLM returned 529 overloaded", tenant=B)
    ops.sweep([*_269_rows(), other], T0 + timedelta(hours=2))
    assert len(ops.incidents) == 2


# ---- stalled rituals -------------------------------------------------------------


def test_a_ritual_failing_with_mixed_errors_is_stalled() -> None:
    rows = [
        row("scrum", T0, attempts=1, error="LLM returned 529"),
        row("scrum", T0 + timedelta(hours=1), attempts=1, error="GitHub returned 502"),
        row("scrum", T0 + timedelta(hours=2), attempts=1, error="connection reset"),
    ]
    cadences = {(A, PROJECT): {"scrum": 1, "weekly_planning": 168}}
    (f,) = detect(rows, T0 + timedelta(hours=2, minutes=1), cadences)
    assert f.signal == "stalled"
    assert f.severity == "medium"
    assert "has not succeeded" in f.sig.text


def test_a_ritual_that_succeeded_recently_is_not_stalled() -> None:
    rows = [
        row("scrum", T0, attempts=1, error="LLM returned 529"),
        row("scrum", T0 + timedelta(minutes=30), status="succeeded"),
        row("scrum", T0 + timedelta(hours=1), attempts=1, error="GitHub returned 502"),
    ]
    cadences = {(A, PROJECT): {"scrum": 1, "weekly_planning": 168}}
    assert detect(rows, T0 + timedelta(hours=1, minutes=5), cadences) == []


# ---- resolution and regression ---------------------------------------------------


def test_quiet_for_a_day_resolves_as_stopped_occurring() -> None:
    ops = Ops()
    rows = _269_rows()
    ops.sweep(rows, T0 + timedelta(hours=2))
    report = ops.sweep(rows, T0 + timedelta(hours=26))
    (inc,) = ops.incidents
    assert report.resolved == [str(inc.id)]
    assert inc.status == "resolved"
    assert inc.resolution == "stopped_occurring"
    assert ops.activity[-1].event == "incident_resolved"
    assert len(ops.emails) == 1  # resolution doesn't email


def test_old_failures_do_not_reopen_a_resolved_incident() -> None:
    ops = Ops()
    rows = _269_rows()
    ops.sweep(rows, T0 + timedelta(hours=2))
    ops.sweep(rows, T0 + timedelta(hours=26))
    report = ops.sweep(rows, T0 + timedelta(hours=27))
    assert not report.changed
    assert ops.incidents[0].status == "resolved"


def test_a_recurrence_after_it_stopped_reopens_high_saying_no_fix() -> None:
    ops = Ops()
    rows = _269_rows()
    ops.sweep(rows, T0 + timedelta(hours=2))
    ops.sweep(rows, T0 + timedelta(hours=26))
    again = [
        row("pr_sync", T0 + timedelta(hours=30), attempts=3, error=_pr_sync_error()),
    ]
    report = ops.sweep([*rows, *again], T0 + timedelta(hours=30))
    (inc,) = ops.incidents
    assert report.regressed == [str(inc.id)]
    assert inc.regression and inc.status == "open"
    assert inc.severity == "high"
    subject, body = ops.emails[-1]
    assert subject.startswith("Incident REGRESSED (high)")
    assert "no fix was ever merged" in body
    assert ops.activity[-1].event == "incident_regressed"


def test_a_recurrence_after_a_fix_is_critical() -> None:
    ops = Ops()
    rows = _269_rows()
    ops.sweep(rows, T0 + timedelta(hours=2))
    inc = ops.incidents[0]
    inc.fix_pr = "https://github.com/example/platform/pull/270"
    ops.store.save(inc)
    ops.sweep(rows, T0 + timedelta(hours=26))
    assert ops.incidents[0].resolution == "fixed"
    again = row("pr_sync", T0 + timedelta(hours=30), attempts=3, error=_pr_sync_error())
    ops.sweep([*rows, again], T0 + timedelta(hours=30))
    assert ops.incidents[0].severity == "critical"
    assert "came back after its fix" in ops.emails[-1][1]


# ---- what may be published --------------------------------------------------------


def test_the_summary_is_redacted_even_for_unquoted_identifiers() -> None:
    ops = Ops()
    err = f"deploy check of {PROJECT} at acme-labs/{PROJECT} failed"
    ops.sweep(
        [row("site_sentry", T0, attempts=3, error=err)],
        T0,
        known_for=lambda t: [PROJECT, f"acme-labs/{PROJECT}", "acme-labs"] if t == A else [],
    )
    (inc,) = ops.incidents
    assert PROJECT not in inc.summary and "acme-labs" not in inc.summary
    assert A not in inc.summary


def test_an_unclassifiable_summary_points_at_the_record() -> None:
    ops = Ops()
    ops.sweep([row("scrum", T0, attempts=3, error="ping @someone about it")], T0)
    (inc,) = ops.incidents
    assert inc.summary == f"details in incident {inc.id}"


def test_the_operator_email_names_the_tenants_privately() -> None:
    ops = Ops()
    ops.sweep(_269_rows(), T0 + timedelta(hours=2))
    _, body = compose_operator_email(ops.incidents[0], "incident_opened")
    assert A in body and PROJECT in body
    assert "never posted publicly" in body


def test_activity_rows_are_the_operators_only() -> None:
    ops = Ops()
    ops.sweep(_269_rows(), T0 + timedelta(hours=2))
    (entry,) = ops.activity
    assert entry.tenant_id is None
    assert entry.extra is not None and A not in str(entry.extra)


def test_a_failing_email_does_not_break_the_sweep() -> None:
    ops = Ops()

    def boom(_s: str, _b: str) -> None:
        raise RuntimeError("SMTP down")

    report = run_incident_sweep(
        rows=_269_rows(), store=ops.store, now=T0 + timedelta(hours=2), notify=boom
    )
    assert len(report.opened) == 1


def test_the_migration_keys_and_scopes_what_the_store_writes() -> None:
    from pathlib import Path

    import minions.incidents.store_postgres as pg

    sql = (Path(pg.__file__).parents[1] / "db" / "migrations" / "0032_incidents.sql").read_text()
    assert "ON incidents (signature) WHERE status <> 'resolved'" in sql
    assert "ALTER TABLE incident_impacts FORCE ROW LEVEL SECURITY" in sql
    assert "PRIMARY KEY (incident_id, tenant_id, project, kind)" in sql


# ---- a pointer summary still reads in the operator's own feed --------------------


def test_the_feed_shows_the_error_when_the_public_summary_is_a_pointer() -> None:
    ops = Ops()
    leaked = f"push failed: token ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4 rejected for {PROJECT}"
    rows = [row("pr_sync", T0 + timedelta(minutes=m), error=leaked) for m in (0, 20, 40)]
    ops.sweep(rows, T0 + timedelta(hours=1))
    (inc,) = ops.incidents
    assert inc.summary.startswith("details in incident ")  # public: still a pointer
    (entry,) = ops.activity
    detail = entry.extra["detail"]
    assert isinstance(detail, str) and detail.startswith("push failed: token")
    assert A not in detail  # the tenant id is replaced even in the private feed


def test_a_readable_summary_needs_no_detail() -> None:
    ops = Ops()
    ops.sweep(_269_rows(), T0 + timedelta(hours=2))
    assert ops.activity[0].extra["detail"] is None
