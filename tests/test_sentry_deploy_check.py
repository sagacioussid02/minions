"""Per-deploy Site Sentry check (#262 chunk 4, openspec tenant-site-sentry D5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from minions.activity import ActivityEntry
from minions.jobs import Job, JobKind
from minions.jobs.models import site_sentry_deploy_key
from minions.models.manifest import Manifest
from minions.scheduled.worker import make_site_sentry_handler
from minions.sentry.alerts import AlertState, mark_open_after_deploy
from minions.sentry.safe_http import SafeResponse
from minions.sentry.tenant import MergedPR, run_deploy_check

TENANT = UUID("fc6c42ab-119b-4dd2-96f1-ad379983cb71")
URL = "https://minionsy.github.io/hello-minions/"
SHA = "1bcfbde9a8c7d6e5f4a3b2c1d0e9f8a7b6c5d4e3"
T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

MANIFEST = Manifest.model_validate(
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


def _response(status: int) -> SafeResponse:
    return SafeResponse(
        url=URL,
        final_url=URL,
        status=status,
        body=b"",
        truncated=False,
        latency_ms=5,
        cert_not_after=None,
        error=None,
    )


class Deploy:
    def __init__(
        self,
        statuses: list[int],
        *,
        pr: MergedPR | None = None,
        send_fails: bool = False,
        revert_fails: bool = False,
    ) -> None:
        self.statuses = list(statuses)
        self.pr = pr
        self.send_fails = send_fails
        self.revert_fails = revert_fails
        self.emails: list[tuple[str, str]] = []
        self.reverts: list[int] = []
        self.activity: list[ActivityEntry] = []
        self.sleeps: list[float] = []
        self.marked: list[bool] = []
        self.probes = 0

    def fetch(self, url: str, timeout: float) -> SafeResponse:
        self.probes += 1
        return _response(self.statuses.pop(0))

    def send(self, subject: str, body: str) -> None:
        if self.send_fails:
            raise RuntimeError("SMTP said no")
        self.emails.append((subject, body))

    def open_revert(self, m: Manifest, pr: MergedPR, url: str) -> str:
        if self.revert_fails:
            raise RuntimeError("Resource not accessible by integration")
        self.reverts.append(pr.number)
        return "https://github.com/minionsy/hello-minions/pull/9"

    def run(self) -> str:
        return run_deploy_check(
            TENANT,
            "hello-minions",
            SHA,
            load_manifest=lambda _t, _p: MANIFEST,
            find_merged_pr=lambda _m, _sha: self.pr,
            open_revert=self.open_revert,
            send=self.send,
            record=self.activity.append,
            mark_open=lambda _t, _p, _at, emailed: self.marked.append(emailed),
            fetch=self.fetch,
            persist=lambda *_: None,
            sleep=self.sleeps.append,
            clock=lambda: T0,
        )


CREW_PR = MergedPR(
    number=7,
    node_id="PR_kw7",
    head="minions/eng/add-contributing-1a2b3c4d",
    html_url="https://github.com/minionsy/hello-minions/pull/7",
)
HUMAN_PR = MergedPR(
    number=8,
    node_id="PR_kw8",
    head="fix-typo",
    html_url="https://github.com/minionsy/hello-minions/pull/8",
)


def test_a_healthy_deploy_sends_nothing() -> None:
    d = Deploy([200])
    assert d.run() == "deploy 1bcfbde ok (check 1 of 3)"
    assert d.emails == [] and d.activity == [] and d.sleeps == []


def test_passing_on_the_second_probe_sends_nothing() -> None:
    d = Deploy([404, 200], pr=CREW_PR)
    assert d.run() == "deploy 1bcfbde ok (check 2 of 3)"
    assert d.sleeps == [60.0]
    assert d.emails == [] and d.reverts == [] and d.marked == []


def test_a_broken_human_deploy_emails_and_opens_no_revert() -> None:
    d = Deploy([404, 404, 404], pr=HUMAN_PR)
    out = d.run()
    assert d.probes == 3 and d.sleeps == [60.0, 60.0]
    assert d.reverts == []
    ((subject, body),) = d.emails
    assert subject == "Your latest deploy of hello-minions broke the site"
    assert SHA[:12] in body and "PR #8" in body
    assert "wasn't from a crew PR" in body
    (row,) = d.activity
    assert row.event == "deploy_check_failed"
    assert row.tenant_id == str(TENANT)
    assert row.extra is not None and row.extra["sha"] == SHA and row.extra["revert_pr"] is None
    assert d.marked == [True]
    assert "failed all 3 checks" in out and "emailed the owner" in out


def test_a_broken_crew_deploy_opens_a_draft_revert_and_links_it() -> None:
    d = Deploy([500, 500, 500], pr=CREW_PR)
    out = d.run()
    assert d.reverts == [7]
    ((_, body),) = d.emails
    assert "https://github.com/minionsy/hello-minions/pull/9" in body
    assert "never merges" in body
    assert d.activity[-1].extra is not None
    assert d.activity[-1].extra["revert_pr"] == "https://github.com/minionsy/hello-minions/pull/9"
    assert "opened draft revert" in out


def test_a_deploy_with_no_pr_still_emails() -> None:
    d = Deploy([404, 404, 404], pr=None)
    d.run()
    ((_, body),) = d.emails
    assert "commit 1bcfbde" in body


def test_a_revert_that_fails_is_reported_and_the_email_still_goes() -> None:
    d = Deploy([404, 404, 404], pr=CREW_PR, revert_fails=True)
    out = d.run()
    assert len(d.emails) == 1
    assert "couldn't" in d.emails[0][1]
    assert "could not open a revert PR" in out


def test_a_notifier_error_never_fails_the_job() -> None:
    d = Deploy([404, 404, 404], send_fails=True)
    out = d.run()
    assert [e.event for e in d.activity] == ["notification_failed", "deploy_check_failed"]
    assert "owner email FAILED" in out
    assert d.marked == [False]  # so the 10-minute tick still sends "down"


def test_the_deploy_email_counts_as_the_down_email() -> None:
    saved: dict[str, AlertState] = {}
    mark_open_after_deploy(
        TENANT,
        "hello-minions",
        T0,
        emailed=True,
        load=lambda _t, _p: None,
        save=lambda _t, _p, s, _n: saved.__setitem__("s", s),
    )
    s = saved["s"]
    assert s.state == "open" and s.notified_open and s.opened_at == T0

    from minions.sentry.alerts import step

    t = step(s, ok=False, now=T0 + timedelta(minutes=10))
    assert t.notice is None  # no second email for the same outage
    t = step(step(t.state, True, T0 + timedelta(minutes=20)).state, True, T0)
    assert t.notice == "recovered"


def test_the_handler_routes_deploy_jobs_by_sha() -> None:
    seen: list[str] = []
    handle = make_site_sentry_handler(
        run=lambda t, p: seen.append("tick") or "tick",
        run_deploy=lambda t, p, sha: seen.append(sha) or "deploy",
    )
    base: dict[str, Any] = {"tenant_id": TENANT, "project": "hello-minions", "run_at": T0}
    assert handle(Job(kind=JobKind.SITE_SENTRY, **base)) == "tick"
    assert handle(Job(kind=JobKind.SITE_SENTRY, payload={"sha": SHA}, **base)) == "deploy"
    assert seen == ["tick", SHA]


def test_the_deploy_key_matches_the_web() -> None:
    assert (
        site_sentry_deploy_key(TENANT, "hello-minions", "abc1234")
        == f"site_sentry_deploy:{TENANT}:hello-minions:abc1234"
    )


# ---- GitHub client -----------------------------------------------------------------


def _client(handler: Any) -> Any:
    from minions.github.client import GitHubClient

    return GitHubClient(
        token="t", repo="minionsy/hello-minions", transport=httpx.MockTransport(handler)
    )


def test_only_the_pr_whose_merge_commit_is_the_sha_is_blamed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/repos/minionsy/hello-minions/commits/{SHA}/pulls"
        return httpx.Response(
            200,
            json=[
                {"number": 5, "node_id": "a", "merged_at": None, "merge_commit_sha": SHA},
                {"number": 6, "node_id": "b", "merged_at": "x", "merge_commit_sha": "other"},
                {
                    "number": 7,
                    "node_id": "PR_kw7",
                    "merged_at": "2026-12-10T11:58:00Z",
                    "merge_commit_sha": SHA,
                    "head": {"ref": "minions/eng/x"},
                    "html_url": "https://github.com/minionsy/hello-minions/pull/7",
                },
            ],
        )

    found = _client(handler).merged_pull_request_for_commit(SHA)
    assert found == {
        "number": 7,
        "node_id": "PR_kw7",
        "head": "minions/eng/x",
        "html_url": "https://github.com/minionsy/hello-minions/pull/7",
    }


def test_the_revert_is_opened_as_a_draft_through_graphql() -> None:
    import json

    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/graphql"
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"data": {"revertPullRequest": {"revertPullRequest": {"url": "u"}}}}
        )

    url = _client(handler).open_draft_revert(pull_request_node_id="PR_kw7", title="t", body="b")
    assert url == "u"
    assert "draft: true" in bodies[0]["query"]
    assert "merge" not in bodies[0]["query"].lower()
    assert bodies[0]["variables"]["id"] == "PR_kw7"


def test_a_graphql_error_raises() -> None:
    from minions.github.client import GitHubError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errors": [{"message": "no permission"}]})

    with pytest.raises(GitHubError, match="no permission"):
        _client(handler).open_draft_revert(pull_request_node_id="x", title="t", body="b")
