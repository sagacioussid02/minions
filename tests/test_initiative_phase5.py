"""Crew initiative phase 5: outcomes, learning, demotion, pause, scorecard (#337)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.initiative.capacity import Capacity, CapacityInputs
from minions.initiative.collect import CollectContext
from minions.initiative.models import InitiativeItem, WorkProposal
from minions.initiative.outcomes import OutcomeDeps, demoted, scorecard, track_project
from minions.initiative.run import run_initiative
from minions.initiative.score import ScoreInputs, decide
from minions.initiative.store import InitiativeStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest

TENANT = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
PR = "https://github.com/acme/demo-app/pull/7"


def _manifest(**over: object) -> Manifest:
    raw: dict[str, object] = {
        "name": "demo-app",
        "description": "a demo",
        "source": {"kind": "github", "repo": "acme/demo-app"},
        "weekly_budget_usd": 5,
        "monthly_budget_usd": 20,
        "owner": "owner@example.test",
        "tenant_id": TENANT,
    }
    raw.update(over)
    return Manifest.model_validate(raw)


class _GH:
    def __init__(self, state: str = "open", merged: bool = False) -> None:
        self.state, self.merged = state, merged
        self.comments: list[dict[str, Any]] = []
        self.merged_prs: list[dict[str, Any]] = []

    def get_pull_request(self, number: int) -> Any:
        return SimpleNamespace(state=self.state, merged=self.merged, merged_at=None)

    def list_issue_comments(self, *, number: int) -> list[dict[str, Any]]:
        return self.comments

    def list_merged_pull_requests(self, **kw: Any) -> list[dict[str, Any]]:
        return self.merged_prs


class _Env:
    def __init__(self, tmp_path: Path, gh: _GH | None = None) -> None:
        self.items = InitiativeStore(tmp_path / "i.json")
        self.decisions = DecisionStore(tmp_path / "d.json")
        self.gh = gh or _GH()
        self.runs: list[EngineerRunRecord] = []
        self.facts: list[Any] = []
        self.alerts: list[tuple[str, str]] = []

    def item(
        self, state: str = "started", decision: str = "approved", **over: Any
    ) -> InitiativeItem:
        d = Decision(
            project="demo-app", type=DecisionType.BUG, summary="s", rationale="r",
            proposer_role="manager", proposer_agent_id="manager@demo-app",
        )  # fmt: skip
        d.status = DecisionStatus(decision)
        d.resolved_reason = over.pop("reason", None)
        self.decisions.save(d)
        base: dict[str, Any] = {
            "tenant_id": TENANT, "project": "demo-app", "signature": str(d.id), "source": "ci",
            "kind": "bug", "tier": "auto", "title": "Fix the date test", "proposer_role": "manager",
            "state": state, "decision_id": str(d.id), "created_at": NOW - timedelta(days=3),
        }  # fmt: skip
        base.update(over)
        return self.items.save(InitiativeItem(**base))

    def run(self, item: InitiativeItem, **over: Any) -> None:
        base: dict[str, Any] = {
            "decision_id": item.decision_id, "project": "demo-app",
            "completed_at": NOW - timedelta(days=1), "pr_url": PR, "pr_number": 7,
        }  # fmt: skip
        base.update(over)
        self.runs.append(EngineerRunRecord(**base))

    def track(self, now: datetime = NOW, dry_run: bool = False) -> list[Any]:
        deps = OutcomeDeps(
            initiative_store=self.items,
            decision_store=self.decisions,
            runs=self.runs,
            learn=lambda tid, rec: self.facts.append((tid, rec)),
            alert=lambda s, b: self.alerts.append((s, b)),
            gh=self.gh,
        )
        return track_project(_manifest(), TENANT, deps, now=now, dry_run=dry_run)

    def state(self, item: InitiativeItem) -> str:
        got = self.items.get(item.id)
        assert got is not None
        return got.state


def test_open_then_merged_frees_the_slot(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    item = env.item()
    env.run(item)
    env.track()
    assert env.state(item) == "pr_open"
    assert env.items.count_in_flight(TENANT, "demo-app") == 1
    env.gh.merged = True
    env.track()
    assert env.state(item) == "merged"
    assert env.items.count_in_flight(TENANT, "demo-app") == 0


def test_closing_the_pr_is_a_decline_with_the_owners_words(tmp_path: Path) -> None:
    env = _Env(tmp_path, _GH(state="closed"))
    env.gh.comments = [
        {"user": "owner", "body": "We are deleting that module next week."},
        {"user": "ci[bot]", "body": "build passed"},
        {"user": "owner", "body": "🤖 crew note"},
    ]
    item = env.item(state="pr_open")
    env.run(item)
    env.track()
    assert env.state(item) == "closed_by_owner"
    ((tenant, fact),) = env.facts
    assert tenant == TENANT and fact.agent_id == "manager@demo-app"
    assert "Fix the date test" in fact.fact and "deleting that module" in fact.fact
    assert item.signature in env.items.cooled_signatures(TENANT, "demo-app", NOW)


def test_rejected_is_a_decline_but_a_timeout_or_stopped_run_is_not(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    rejected = env.item("proposed", "rejected", reason="not now")
    timed_out = env.item("proposed", "rejected", reason="timeout (no operator response in 72h)")
    stopped = env.item()
    env.run(stopped, pr_url=None, pr_number=None, skipped=True, skip_reason="anchors",
            completed_at=NOW - timedelta(days=3))  # fmt: skip
    retrying = env.item()
    env.run(retrying, pr_url=None, pr_number=None, skipped=True)
    approved = env.item("proposed", "approved")
    env.track()
    assert env.state(rejected) == "closed_by_owner"
    assert env.state(timed_out) == "dropped"
    assert env.state(stopped) == "dropped"
    assert env.state(retrying) == "started"  # may still be retried
    assert env.state(approved) == "started"
    assert len(env.facts) == 1


def test_a_pr_the_crew_replaced_is_not_a_decline(tmp_path: Path) -> None:
    env = _Env(tmp_path, _GH(state="closed"))
    item = env.item(state="pr_open")
    env.run(item, superseded_at=NOW)
    env.track()
    assert env.state(item) == "dropped" and env.facts == []


def test_a_revert_pauses_the_project_once(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    item = env.item(state="merged", pr_url=PR)
    env.items.update(item.id, state="merged", now=NOW - timedelta(days=2))
    env.gh.merged_prs = [{"number": 9, "head": "revert-7-minions/x", "title": "Revert"}]
    env.track()
    assert env.state(item) == "reverted"
    assert env.items.paused(TENANT, "demo-app") is not None
    ((subject, body),) = env.alerts
    assert "paused" in subject and "minions initiative resume demo-app" in body
    env.items.resume(TENANT, "demo-app")
    env.track()
    assert env.items.paused(TENANT, "demo-app") is None and len(env.alerts) == 1


def test_dry_run_records_nothing(tmp_path: Path) -> None:
    env = _Env(tmp_path, _GH(state="closed"))
    item = env.item(state="pr_open")
    env.run(item)
    assert [c.state for c in env.track(dry_run=True)] == ["closed_by_owner"]
    assert env.state(item) == "pr_open" and env.facts == []


def _outcomes(merged: int, declined: int, newest: datetime = NOW) -> list[InitiativeItem]:
    return [
        InitiativeItem(
            tenant_id=TENANT,
            project="demo-app",
            signature=f"s{n}",
            source="ci",
            kind="bug",
            tier="auto",
            title="t",
            proposer_role="manager",
            state="merged" if n < merged else "closed_by_owner",
            resolved_at=newest - timedelta(hours=n),
        )  # fmt: skip
        for n in range(merged + declined)
    ]


def test_demotion_needs_ten_outcomes_below_sixty_percent_and_lapses() -> None:
    assert not demoted(_outcomes(1, 8), NOW)  # only 9
    assert not demoted(_outcomes(6, 4), NOW)
    assert demoted(_outcomes(5, 5), NOW)
    assert not demoted(_outcomes(5, 5), NOW + timedelta(days=15))


def test_a_demoted_project_asks_before_starting() -> None:
    p = WorkProposal(
        kind="bug", size="s", title="Fix the date test", acceptance="The test passes.",
        confidence=0.9, predicted_paths=["src/dates.py"],
    )  # fmt: skip
    good = ScoreInputs(acceptance_rate=0.9, signal_strength=1.0)
    assert decide(p, _manifest(), good).tier == "auto"
    low = ScoreInputs(acceptance_rate=0.9, signal_strength=1.0, demoted=True)
    assert decide(p, _manifest(), low).tier == "default_yes"


def test_scorecard_counts_the_week_and_its_spend(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    env.item("proposed")
    merged = env.item()
    env.items.update(merged.id, state="merged", now=NOW - timedelta(days=1))
    env.item("dropped", decision_id=None)  # never filed
    costs = [
        SimpleNamespace(project="demo-app", role="initiative:manager", decision_id="",
                        cost_usd=0.03, timestamp=NOW - timedelta(days=1)),
        SimpleNamespace(project="demo-app", role="engineer", decision_id=merged.decision_id,
                        cost_usd=0.2, timestamp=NOW - timedelta(days=1)),
        SimpleNamespace(project="demo-app", role="engineer", decision_id="other",
                        cost_usd=9.0, timestamp=NOW - timedelta(days=1)),
        SimpleNamespace(project="demo-app", role="initiative:manager", decision_id="",
                        cost_usd=9.0, timestamp=NOW - timedelta(days=30)),
    ]  # fmt: skip
    card = scorecard("demo-app", TENANT, env.items, costs, now=NOW)
    assert (card.proposed, card.started, card.merged, card.declined) == (2, 1, 1, 0)
    assert round(card.spend_usd, 2) == 0.23
    assert "2 proposed · 1 started · 1 merged" in card.line() and not card.empty
    assert scorecard("quiet", TENANT, env.items, [], now=NOW).empty


def test_outcomes_are_tracked_even_when_initiative_is_off(tmp_path: Path) -> None:
    seen: list[str] = []

    def track(m: Manifest, tenant: str, now: datetime) -> list[str]:
        seen.append(m.name)
        return ["'x' → merged: PR #1 merged"]

    report = run_initiative(
        [_manifest(initiative={"enabled": False})],
        tenant_for=lambda m: TENANT,
        capacity_for=lambda m: Capacity(m.name, True, (), CapacityInputs()),
        context_for=lambda m, t: CollectContext(manifest=m, tenant_id=t),
        model_for=lambda m: lambda role: "claude-sonnet-4-6",
        call_for=None,
        collectors=[],
        initiative_store=InitiativeStore(tmp_path / "i.json"),
        decision_store=DecisionStore(tmp_path / "d.json"),
        notifier=SimpleNamespace(),  # type: ignore[arg-type]
        track=track,
    )
    assert seen == ["demo-app"]
    assert "PR #1 merged" in report.to_markdown()


def test_friday_digest_has_the_crew_section(tmp_path: Path) -> None:
    from minions.scheduled.friday_digest import run_friday_digest

    report = run_friday_digest(
        projects_dir=tmp_path,
        store=DecisionStore(tmp_path / "d.json"),
        notifier=SimpleNamespace(),  # type: ignore[arg-type]
        send=False,
        initiative_lines=lambda: ["- **demo-app**: 1 proposed"],
    )
    assert "## Taken on by the crew" in report.body and "demo-app" in report.body
