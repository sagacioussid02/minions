"""Site alert state + owner email (#262, openspec tenant-site-sentry D5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from minions.activity import ActivityEntry
from minions.scheduled.site_sentry import ProbeSample, SiteSentryOutcome
from minions.sentry.alerts import AlertState, step, update_alert

TENANT = UUID("fc6c42ab-119b-4dd2-96f1-ad379983cb71")
URL = "https://minionsy.github.io/hello-minions/"
T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
TICK = timedelta(minutes=10)


def _outcome(ok: bool) -> SiteSentryOutcome:
    sample = ProbeSample(
        check_path="/",
        ok=ok,
        status_code=200 if ok else 404,
        latency_ms=120,
        error=None if ok else "expected 200, got 404",
        cert_expires_at=None,
    )
    return SiteSentryOutcome(project="hello-minions", status="probed", samples=[sample])


class Site:
    """The alert's store, notifier and activity log, in memory."""

    def __init__(self, *, send_fails: bool = False) -> None:
        self.state: AlertState | None = None
        self.emails: list[tuple[datetime, str]] = []
        self.activity: list[ActivityEntry] = []
        self.send_fails = send_fails
        self.now = T0
        self.notes: list[str | None] = []

    def tick(self, ok: bool, *, after: timedelta = TICK) -> None:
        self.now += after
        note = update_alert(
            TENANT,
            "hello-minions",
            URL,
            _outcome(ok),
            self.now,
            load=lambda _t, _p: self.state,
            save=self._save,
            send=self._send,
            record=self.activity.append,
        )
        self.notes.append(note)

    def _save(self, _t: UUID, _p: str, s: AlertState, _now: datetime) -> None:
        self.state = s

    def _send(self, subject: str, _body: str) -> None:
        if self.send_fails:
            raise RuntimeError("SMTP said no")
        self.emails.append((self.now, subject))

    @property
    def subjects(self) -> list[str]:
        return [s for _, s in self.emails]

    @property
    def events(self) -> list[str]:
        return [e.event for e in self.activity]


def test_one_failure_is_not_an_outage() -> None:
    site = Site()
    site.tick(ok=False)
    site.tick(ok=True)
    assert site.emails == []
    assert site.events == []


def test_twelve_failing_ticks_send_one_email() -> None:
    site = Site()
    for _ in range(12):
        site.tick(ok=False)
    assert site.subjects == ["hello-minions is down"]
    assert site.events == ["site_down"]
    assert site.state is not None and site.state.state == "open"


def test_recovery_sends_one_all_clear() -> None:
    site = Site()
    for _ in range(3):
        site.tick(ok=False)
    site.tick(ok=True)
    assert site.subjects == ["hello-minions is down"]  # one pass doesn't close it
    for _ in range(5):
        site.tick(ok=True)
    assert site.subjects == ["hello-minions is down", "hello-minions is back up"]
    assert site.events == ["site_down", "site_recovered"]


def test_flapping_within_the_grace_window_sends_nothing_at_once() -> None:
    site = Site()
    site.tick(ok=False)
    site.tick(ok=False)  # down email
    site.tick(ok=True)
    site.tick(ok=True)  # all clear
    site.tick(ok=False)
    site.tick(ok=False)  # reopened 20 min after the all clear
    assert site.subjects == ["hello-minions is down", "hello-minions is back up"]
    assert site.events[-1] == "site_down"


def test_reopened_and_still_down_30_minutes_later_sends_down_again() -> None:
    site = Site()
    for ok in (False, False, True, True, False, False):
        site.tick(ok=ok)
    reopened_at = site.now
    site.tick(ok=False)
    site.tick(ok=False)
    assert len(site.emails) == 2  # 20 min after the reopen: still waiting
    site.tick(ok=False)  # 30 min
    assert site.emails[-1] == (reopened_at + timedelta(minutes=30), "hello-minions is down again")
    for _ in range(6):
        site.tick(ok=False)
    assert len(site.emails) == 3


def test_a_site_that_keeps_flapping_is_not_silent_forever() -> None:
    # Down 20 minutes, up 20 minutes, over and over: each silent close keeps
    # the original all-clear time, so the grace runs out.
    site = Site()
    site.tick(ok=False)
    site.tick(ok=False)
    site.tick(ok=True)
    site.tick(ok=True)
    for _ in range(4):
        for ok in (False, False, True, True):
            site.tick(ok=ok)
    downs = [s for s in site.subjects if s.endswith("is down")]
    assert len(downs) >= 2


def test_a_silent_reopen_that_recovers_sends_no_all_clear() -> None:
    site = Site()
    for ok in (False, False, True, True, False, False, True, True):
        site.tick(ok=ok)
    assert site.subjects == ["hello-minions is down", "hello-minions is back up"]
    assert site.events == ["site_down", "site_recovered", "site_down", "site_recovered"]


def test_a_notifier_error_never_fails_the_job_and_retries_next_probe() -> None:
    site = Site(send_fails=True)
    site.tick(ok=False)
    site.tick(ok=False)
    assert site.emails == []
    assert site.events == ["site_down", "notification_failed"]
    assert site.activity[-1].error == "SMTP said no"
    assert site.notes[-1] is not None and "owner email FAILED" in site.notes[-1]

    site.send_fails = False
    site.tick(ok=False)
    assert site.subjects == ["hello-minions is down"]  # the retry, not "down again"
    site.tick(ok=False)
    assert len(site.emails) == 1


def test_activity_rows_carry_the_tenant_and_the_failure() -> None:
    site = Site()
    site.tick(ok=False)
    site.tick(ok=False)
    (row,) = site.activity
    assert row.tenant_id == str(TENANT)
    assert row.project == "hello-minions"
    assert row.error == "expected 200, got 404"
    assert row.extra == {"url": URL, "emailed": True}


def test_the_email_names_the_url_and_what_failed() -> None:
    from minions.sentry.alerts import compose

    subject, body = compose("down", "hello-minions", URL, _outcome(False), AlertState())
    assert subject == "hello-minions is down"
    assert URL in body
    assert "/: expected 200, got 404" in body
    _, back = compose("recovered", "hello-minions", URL, _outcome(True), AlertState(opened_at=T0))
    assert "at 12:00 UTC on Dec 10" in back


@pytest.mark.parametrize("ok", [True, False])
def test_step_is_pure(ok: bool) -> None:
    s = AlertState()
    step(s, ok, T0)
    assert s == AlertState()


def test_the_tick_hands_each_probe_to_the_alert_and_reports_it() -> None:
    from minions.models.manifest import Manifest
    from minions.sentry.safe_http import SafeResponse
    from minions.sentry.tenant import run_tenant_site_sentry

    manifest = Manifest.model_validate(
        {
            "name": "hello-minions",
            "description": "d",
            "owner": "o@example.com",
            "weekly_budget_usd": 1,
            "monthly_budget_usd": 1,
            "tenant_id": str(TENANT),
            "source": {"kind": "github", "repo": "minionsy/hello-minions"},
            "deploy": {
                "target": "generic",
                "production_url": URL,
                "production_url_source": "deployment",
            },
        }
    )
    seen: list[tuple[str, bool]] = []

    def on_probe(
        t: UUID, p: str, url: str, outcome: SiteSentryOutcome, now: datetime
    ) -> str | None:
        assert t == TENANT and p == "hello-minions"
        seen.append((url, all(s.ok for s in outcome.samples)))
        return "alert opened"

    def fetch(url: str, timeout: float) -> SafeResponse:
        return SafeResponse(
            url=url,
            final_url=url,
            status=404,
            body=b"",
            truncated=False,
            latency_ms=5,
            cert_not_after=None,
            error=None,
        )

    out = run_tenant_site_sentry(
        TENANT,
        "hello-minions",
        load_manifest=lambda _t, _p: manifest,
        find_deployment=lambda _m: None,
        record_url=lambda *_: False,
        fetch=fetch,
        persist=lambda *_: None,
        on_probe=on_probe,
        now=T0,
    )
    assert seen == [(URL, False)]
    assert out.endswith("; alert opened")


def test_the_table_is_keyed_by_tenant_and_matches_the_upsert() -> None:
    import inspect
    from pathlib import Path

    from minions.sentry import alerts

    sql = (
        Path(alerts.__file__).parent.parent / "db" / "migrations" / "0031_site_alerts.sql"
    ).read_text()
    assert "PRIMARY KEY (tenant_id, project)" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "ON CONFLICT (tenant_id, project)" in inspect.getsource(alerts.save_alert_state)
    # The founder's table is left alone (its key has no tenant_id).
    assert "ALTER TABLE site_alert_state" not in sql
