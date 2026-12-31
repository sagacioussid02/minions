"""Crew initiative phase 3: grounding, tiers, filing, proceed-on-silence (#337)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.approval.service import proceed_default_yes, sweep_timeouts
from minions.approval.store import DecisionStore
from minions.initiative.collect import SweepSignals
from minions.initiative.filing import (
    AUTO_REASON,
    DEFAULT_YES_REASON,
    file_proposal,
    pr_preamble,
)
from minions.initiative.grounding import GroundingInputs, grounding_reasons
from minions.initiative.models import Evidence, Signal, WorkProposal
from minions.initiative.policy import classify_paths, classify_text
from minions.initiative.score import ScoreInputs, decide
from minions.initiative.store import InitiativeStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest

TENANT = "11111111-1111-1111-1111-111111111111"
T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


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


SIGNAL = Signal(
    source="health",
    project="demo-app",
    tenant_id=TENANT,
    signature="sig-health",
    title="/health has 404'd 43 times",
    strength=1.0,
    evidence=[
        Evidence(id="health:aaaa1111", kind="sample", ref="4894", quote="404"),
        Evidence(id="path:bbbb2222", kind="path", ref="app/main.py:2", quote="app = App()"),
        Evidence(id="issue:cccc3333", kind="issue", ref="#12"),
    ],
)


def _proposal(**over: Any) -> WorkProposal:
    base: dict[str, Any] = {
        "kind": "bug",
        "size": "s",
        "title": "Add the missing /health route",
        "why_now": "The uptime check has failed 43 times in a row.",
        "evidence_ids": ["health:aaaa1111"],
        "acceptance": "GET /health returns 200 and a test covers it.",
        "delegate_to": "engineer",
        "predicted_paths": ["app/main.py", "tests/test_health.py"],
        "confidence": 0.9,
    }
    base.update(over)
    return WorkProposal.model_validate(base)


def _grounding(**over: Any) -> GroundingInputs:
    base: dict[str, Any] = {
        "sweep": SweepSignals(project="demo-app", signals=[SIGNAL]),
        "files": {"app/main.py", "README.md"},
        "read_file": lambda p: "import x\napp = App()\n" if p == "app/main.py" else None,
        "ref_state": lambda n: "open_issue",
        "roles": {"engineer", "manager", "principal_engineer"},
    }
    base.update(over)
    return GroundingInputs(**base)


class _Notifier:
    def __init__(self) -> None:
        self.requests: list[Decision] = []
        self.resolved: list[Decision] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.requests.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        self.resolved.append(decision)

    def notify_text(self, *, subject: str, body: str) -> None:
        pass


@pytest.fixture
def stores(tmp_path: Path) -> tuple[InitiativeStore, DecisionStore, _Notifier]:
    return (
        InitiativeStore(tmp_path / "initiative.json"),
        DecisionStore(tmp_path / "decisions.json"),
        _Notifier(),
    )


def _file(stores: tuple[InitiativeStore, DecisionStore, _Notifier], proposal: WorkProposal,
          *, manifest: Manifest | None = None, dry_run: bool = False,
          score_inputs: ScoreInputs | None = None, now: datetime = T0,
          grounding: GroundingInputs | None = None) -> Any:  # fmt: skip
    items, decisions, notifier = stores
    return file_proposal(
        proposal,
        manifest=manifest or _manifest(),
        tenant_id=TENANT,
        grounding=grounding or _grounding(),
        score_inputs=score_inputs or ScoreInputs(acceptance_rate=0.9),
        initiative_store=items,
        decision_store=decisions,
        notifier=notifier,  # type: ignore[arg-type]
        now=now,
        dry_run=dry_run,
    )


# ---- policy ---------------------------------------------------------------


def test_policy_protects_baseline_classes_whatever_the_manifest_says() -> None:
    m = _manifest()
    assert not classify_text("Rotate the API key for the mailer", m).ok
    assert not classify_text("Fix the login redirect", m).ok
    assert classify_text("Fix a typo in the README", m).ok
    assert not classify_paths([".github/workflows/ci.yml"], m).ok
    assert not classify_paths(["db/migrations/0041_x.sql"], m).ok
    assert not classify_paths(["package.json"], m).ok
    assert classify_paths(["src/app/page.tsx"], m).ok
    assert not classify_paths(["src/app/page.tsx"], m, risky_paths=["src/app/**"]).ok


# ---- grounding ------------------------------------------------------------


def test_grounded_proposal_has_no_reasons() -> None:
    assert grounding_reasons(_proposal(), _grounding()) == []


def test_grounding_rejects_invented_or_stale_evidence() -> None:
    inp = _grounding()
    assert "cites no evidence" in grounding_reasons(_proposal(evidence_ids=[]), inp)
    assert any(
        "no collector found" in r
        for r in grounding_reasons(_proposal(evidence_ids=["health:deadbeef"]), inp)
    )
    # The quoted line changed since the collector read it.
    stale = _grounding(read_file=lambda p: "import x\napp = Other()\n")
    assert any(
        "no longer says" in r
        for r in grounding_reasons(_proposal(evidence_ids=["path:bbbb2222"]), stale)
    )
    gone = _grounding(files={"README.md"})
    assert any(
        "isn't in the repo" in r
        for r in grounding_reasons(_proposal(evidence_ids=["path:bbbb2222"]), gone)
    )
    closed = _grounding(ref_state=lambda n: "closed_issue")
    assert any(
        "closed issue" in r
        for r in grounding_reasons(_proposal(evidence_ids=["issue:cccc3333"]), closed)
    )


def test_grounding_checks_acceptance_paths_and_roster() -> None:
    inp = _grounding()
    assert any("done looks like" in r for r in grounding_reasons(_proposal(acceptance=" "), inp))
    assert any(
        "outside the repo" in r
        for r in grounding_reasons(_proposal(predicted_paths=["../etc/passwd"]), inp)
    )
    assert any(
        "isn't on this project's roster" in r
        for r in grounding_reasons(_proposal(delegate_to="wizard"), inp)
    )


# ---- tiers ----------------------------------------------------------------


def test_small_checkable_bug_with_good_record_is_auto() -> None:
    v = decide(_proposal(), _manifest(), ScoreInputs(acceptance_rate=0.9, signal_strength=1.0))
    assert v.tier == "auto"
    assert v.ceiling == "auto"


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"kind": "feature"}, "owner"),
        ({"title": "Rotate the stripe credential"}, "owner"),
        ({"predicted_paths": [".github/workflows/ci.yml"]}, "owner"),
        ({"source": "dependabot"}, "owner"),
        ({"size": "m"}, "default_yes"),
        ({"acceptance": "It feels nicer."}, "default_yes"),
        ({"kind": "chore", "title": "Delete 93 leftover branches"}, "default_yes"),
    ],
)
def test_caps_lower_the_tier(over: dict[str, Any], expected: str) -> None:
    v = decide(
        _proposal(**over), _manifest(), ScoreInputs(acceptance_rate=0.9, signal_strength=1.0)
    )
    assert v.tier == expected
    assert v.reasons


def test_no_checks_caps_code_but_not_docs() -> None:
    inputs = ScoreInputs(acceptance_rate=0.9, signal_strength=1.0, has_preflight=False)
    assert decide(_proposal(), _manifest(), inputs).tier == "default_yes"
    docs = _proposal(kind="docs", acceptance="The link check passes.")
    assert decide(docs, _manifest(), inputs).tier == "auto"


def test_low_score_goes_to_owner_and_no_charter_drops_code() -> None:
    weak = ScoreInputs(acceptance_rate=0.1, signal_strength=0.1)
    assert decide(_proposal(confidence=0.2), _manifest(), weak).tier == "owner"
    no_charter = ScoreInputs(acceptance_rate=0.9, has_charter=False)
    assert decide(_proposal(), _manifest(), no_charter).tier is None
    assert decide(_proposal(kind="docs"), _manifest(), no_charter).tier is not None


# ---- filing ---------------------------------------------------------------


def test_auto_files_approved_and_started(stores: Any) -> None:
    items, decisions, notifier = stores
    r = _file(stores, _proposal())
    assert (r.outcome, r.item.tier) == ("started", "auto")
    d = decisions.get(r.decision.id)
    assert d.status == DecisionStatus.APPROVED
    assert d.resolved_reason == AUTO_REASON
    assert d.initiative_tier == "auto"
    assert d.type == DecisionType.BUG
    assert items.get(r.item.id).state == "started"
    assert notifier.resolved and not notifier.requests


def test_default_yes_waits_with_a_deadline(stores: Any) -> None:
    _, decisions, notifier = stores
    r = _file(stores, _proposal(size="m"))
    assert (r.outcome, r.item.tier) == ("proposed", "default_yes")
    d = decisions.get(r.decision.id)
    assert d.status == DecisionStatus.PENDING
    assert d.proceed_after == T0 + timedelta(hours=72)
    assert notifier.requests


def test_owner_tier_has_no_deadline(stores: Any) -> None:
    _, decisions, _ = stores
    r = _file(stores, _proposal(kind="feature"))
    assert r.item.tier == "owner"
    d = decisions.get(r.decision.id)
    assert d.proceed_after is None
    assert d.risk == "medium"


def test_dedupe_and_cool_off(stores: Any) -> None:
    items, _, _ = stores
    first = _file(stores, _proposal(size="m"))
    again = _file(stores, _proposal(size="m"))
    assert again.outcome is None and again.reason == "already open"
    items.update(first.item.id, state="closed_by_owner", now=T0)
    cooled = _file(stores, _proposal(size="m"), now=T0 + timedelta(days=2))
    assert cooled.outcome is None and "declined" in cooled.reason


def test_ungrounded_is_recorded_dropped(stores: Any) -> None:
    items, decisions, _ = stores
    r = _file(stores, _proposal(evidence_ids=["health:deadbeef"]))
    assert r.outcome == "dropped" and r.reason.startswith("ungrounded")
    assert items.get(r.item.id).state == "dropped"
    assert decisions.list_by_status(DecisionStatus.PENDING) == []


def test_weekly_cap_defers(stores: Any) -> None:
    m = _manifest(initiative={"max_filed_per_week": 1})
    _file(stores, _proposal(size="m"), manifest=m)
    other = Signal(**{**SIGNAL.model_dump(), "signature": "sig-other"})
    r = _file(
        stores,
        _proposal(size="m", title="Another thing"),
        manifest=m,
        grounding=_grounding(sweep=SweepSignals(project="demo-app", signals=[other])),
    )
    assert r.outcome == "deferred" and "weekly cap" in r.reason


def test_dry_run_saves_nothing(stores: Any) -> None:
    items, decisions, notifier = stores
    r = _file(stores, _proposal(), dry_run=True)
    assert r.outcome == "started" and r.reason == "would file as auto"
    assert items.list_for_project(TENANT, "demo-app") == []
    assert decisions.list_by_status(DecisionStatus.APPROVED) == []
    assert not notifier.resolved


# ---- proceed on silence ---------------------------------------------------


def _pending(decisions: DecisionStore, tier: str | None, hours: int = 72) -> Decision:
    d = Decision(
        project="demo-app",
        type=DecisionType.OTHER,
        summary="Crew initiative: x",
        rationale="r",
        proposer_role="manager",
        proposer_agent_id="manager@demo-app",
        initiative_tier=tier,  # type: ignore[arg-type]
        proceed_after=T0 + timedelta(hours=hours) if tier == "default_yes" else None,
        created_at=T0,
    )
    decisions.save(d)
    return d


def test_default_yes_is_not_rejected_at_ttl_and_goes_ahead_at_deadline(stores: Any) -> None:
    _, decisions, notifier = stores
    dy = _pending(decisions, "default_yes", hours=96)
    owner = _pending(decisions, "owner")
    later = T0 + timedelta(hours=80)
    timed_out = sweep_timeouts(store=decisions, notifier=notifier, ttl_hours=72, now=later)
    assert [d.id for d in timed_out] == [owner.id]
    assert proceed_default_yes(store=decisions, notifier=notifier, now=later) == []

    seen: list[Decision] = []
    done = proceed_default_yes(
        store=decisions, notifier=notifier, now=T0 + timedelta(hours=96), on_proceed=seen.append
    )
    assert [d.id for d in done] == [dy.id]
    got = decisions.get(dy.id)
    assert got.status == DecisionStatus.APPROVED
    assert got.resolved_reason == DEFAULT_YES_REASON.format(hours="96")
    assert seen and seen[0].id == dy.id


def test_kill_switch_restores_the_old_timeout(stores: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _, decisions, notifier = stores
    dy = _pending(decisions, "default_yes")
    monkeypatch.setenv("MINIONS_INITIATIVE", "off")
    later = T0 + timedelta(hours=100)
    assert proceed_default_yes(store=decisions, notifier=notifier, now=later) == []
    timed_out = sweep_timeouts(store=decisions, notifier=notifier, ttl_hours=72, now=later)
    assert [d.id for d in timed_out] == [dy.id]


def test_project_switch_off_also_restores_the_timeout(stores: Any) -> None:
    _, decisions, notifier = stores
    dy = _pending(decisions, "default_yes")
    later = T0 + timedelta(hours=100)
    assert (
        proceed_default_yes(
            store=decisions, notifier=notifier, now=later, initiative_on=lambda d: False
        )
        == []
    )
    out = sweep_timeouts(
        store=decisions, notifier=notifier, ttl_hours=72, now=later, initiative_on=lambda d: False
    )
    assert [d.id for d in out] == [dy.id]


def test_daily_monitor_switch_reads_manifests(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.scheduled.daily_monitor import initiative_switch

    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", "founder")
    founder = _manifest(name="mine", tenant_id=None)
    off = _manifest(name="quiet", initiative={"enabled": False})
    on = initiative_switch({"mine": founder, "quiet": off, "demo": _manifest()})
    d = Decision.model_validate(
        {
            "project": "mine",
            "type": "other",
            "summary": "s",
            "rationale": "r",
            "proposer_role": "manager",
            "proposer_agent_id": "m",
        }  # fmt: skip
    )
    assert on(d)
    assert on(d.model_copy(update={"tenant_id": "founder"}))
    assert not on(d.model_copy(update={"project": "quiet", "tenant_id": TENANT}))
    assert on(d.model_copy(update={"project": "demo-app", "tenant_id": TENANT}))
    assert not on(d.model_copy(update={"project": "unknown"}))


# ---- PR preamble and dossier ----------------------------------------------


def test_pr_preamble_says_who_started_it() -> None:
    base = Decision.model_validate(
        {
            "project": "p",
            "type": "other",
            "summary": "s",
            "rationale": "r",
            "proposer_role": "manager",
            "proposer_agent_id": "m",
        }  # fmt: skip
    )
    assert pr_preamble(base) == ""
    auto = base.model_copy(update={"initiative_tier": "auto"})
    assert "on its own" in pr_preamble(auto) and "Close this PR" in pr_preamble(auto)
    silent = base.model_copy(
        update={"initiative_tier": "default_yes", "resolved_reason": DEFAULT_YES_REASON}
    )
    assert "without owner approval" in pr_preamble(silent)
    approved = base.model_copy(update={"initiative_tier": "owner"})
    assert "approved by the owner" in pr_preamble(approved)
    assert "Close this PR" not in pr_preamble(approved)
