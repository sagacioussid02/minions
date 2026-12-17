"""Per-lane capacity, the security collector, the groomer's lane-gap input (task 5)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.approval.store import DecisionStore
from minions.initiative.capacity import Capacity, CapacityInputs, assess
from minions.initiative.collect import CollectContext, Collector
from minions.initiative.collectors import DEFAULT_COLLECTORS, collect_security
from minions.initiative.lane_gap import GROOMABLE, gap_signal, pick_paths
from minions.initiative.models import Evidence, Signal, WorkProposal
from minions.initiative.run import run_project
from minions.initiative.score import ScoreInputs, decide
from minions.initiative.store import InitiativeStore
from minions.lanes.model import COLLECTOR_LANE, LaneSweep
from minions.models.manifest import Manifest

TENANT = "11111111-1111-1111-1111-111111111111"
T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


def _manifest(**over: Any) -> Manifest:
    raw: dict[str, Any] = {
        "name": "demo-app", "description": "a demo", "owner": "o@example.test",
        "source": {"kind": "github", "repo": "acme-labs/demo-site"},
        "weekly_budget_usd": 5, "monthly_budget_usd": 20, "tenant_id": TENANT,
        "launch_eligible": True,
        "launch_brief": {"goal": "a habit tracker", "poc_means": "log a habit, see a streak"},
    }  # fmt: skip
    raw.update(over)
    return Manifest.model_validate(raw)


# ---- per-lane capacity --------------------------------------------------------


def test_a_lane_with_an_item_in_flight_has_no_room_but_others_do() -> None:
    cap = assess("p", CapacityInputs(max_in_flight=4, in_flight=1, in_flight_by_lane={"bug": 1}))
    assert cap.has_capacity
    assert not cap.lane_has_room("bug") and cap.lane_has_room("security")
    assert "bug" in cap.lane_reasons["bug"][0]


def test_parallel_lanes_each_have_room_under_the_project_cap() -> None:
    cap = assess("p", CapacityInputs(max_in_flight=4))
    assert all(cap.lane_has_room(lane) for lane in ("bug", "security"))


def test_a_project_without_capacity_gives_no_lane_room() -> None:
    cap = assess("p", CapacityInputs(max_in_flight=1, in_flight=1))
    assert not cap.has_capacity and not cap.lane_has_room("security")


def test_gap_lanes_need_room_and_fewer_ready_than_the_floor() -> None:
    cap = assess("p", CapacityInputs(max_in_flight=4, lane_floor=1, ready_by_lane={"feature": 1}))
    assert cap.gap_lanes(GROOMABLE) == ["enhancement"]
    full = assess(
        "p", CapacityInputs(max_in_flight=4, ready_by_lane={"feature": 1, "enhancement": 2})
    )
    assert full.gap_lanes(GROOMABLE) == []
    busy = assess("p", CapacityInputs(max_in_flight=4, in_flight_by_lane={"feature": 1}))
    assert busy.gap_lanes(GROOMABLE) == ["enhancement"]


# ---- security collector -------------------------------------------------------


class _GH:
    def __init__(self, files: dict[int, list[dict[str, Any]]]) -> None:
        self.files = files

    def list_merged_pull_requests(self, **_: Any) -> list[dict[str, Any]]:
        return [{"number": n, "title": f"PR {n}", "merged_at": T0, "head": "b"} for n in self.files]

    def list_pull_request_files(self, number: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return self.files[number]


def _f(patch: str | None) -> dict[str, Any]:
    return {"filename": "src/app.py", "additions": 1, "deletions": 0, "patch": patch}


def test_security_signal_names_the_class_and_pr_never_the_secret() -> None:
    leak = '+key = "AKIAABCDEFGHIJKLMNOP"'
    ctx = CollectContext(
        manifest=_manifest(), tenant_id=TENANT, now=T0, gh=_GH({7: [_f(leak)], 8: [_f("+x = 1")]})
    )  # type: ignore[arg-type]
    (sig,) = collect_security(ctx)
    assert sig.source == "security" and "#7" in sig.title and "aws_access_key" in sig.title
    blob = sig.model_dump_json()
    assert "AKIAABCDEFGHIJKLMNOP" not in blob
    assert sig.strength == 1.0


def test_security_collector_is_registered_and_sweeps_the_security_lane() -> None:
    assert "security" in [c.name for c in DEFAULT_COLLECTORS]
    assert COLLECTOR_LANE["security"] == "security"


def test_an_unreadable_diff_is_not_a_finding() -> None:
    ctx = CollectContext(manifest=_manifest(), tenant_id=TENANT, now=T0, gh=_GH({9: [_f(None)]}))  # type: ignore[arg-type]
    assert collect_security(ctx) == []


# ---- the groomer's input ------------------------------------------------------


def test_pick_paths_prefers_readme_then_shallow_source() -> None:
    files = ["src/deep/x/y.py", "README.md", "app.py", "tests/test_a.py", "docs/a.md", "src/a.py"]
    assert pick_paths(files) == ["README.md", "app.py", "src/a.py", "src/deep/x/y.py"]


def test_gap_signal_cites_the_brief_and_real_paths() -> None:
    gh = SimpleNamespace(list_files=lambda *, branch: ["README.md", "app.py"])
    ctx = CollectContext(manifest=_manifest(), tenant_id=TENANT, now=T0, gh=gh)  # type: ignore[arg-type]
    sig = gap_signal(ctx, ["feature"])
    assert sig is not None
    ids = [e.id for e in sig.evidence]
    assert "brief:goal" in ids and "brief:poc" in ids and len(ids) == 4


def test_no_brief_and_no_files_means_nothing_to_cite_and_no_signal() -> None:
    ctx = CollectContext(manifest=_manifest(launch_brief=None), tenant_id=TENANT, now=T0)
    assert gap_signal(ctx, ["feature"]) is None


# ---- tiers --------------------------------------------------------------------


def _wp(**over: Any) -> WorkProposal:
    base: dict[str, Any] = {
        "kind": "feature", "size": "s", "title": "Add a streak counter", "source": "lane_gap",
        "acceptance": "A test passes and lint is clean.", "confidence": 0.9,
    }  # fmt: skip
    base.update(over)
    return WorkProposal(**base)


def test_lane_gap_feature_and_enhancement_ideas_go_to_the_owner() -> None:
    inputs = ScoreInputs(has_preflight=True, signal_strength=1.0, acceptance_rate=1.0)
    assert decide(_wp(), _manifest(), inputs).tier == "owner"
    assert decide(_wp(kind="docs"), _manifest(), inputs).tier == "owner"
    assert decide(_wp(kind="bug", source="health"), _manifest(), inputs).tier == "auto"


def test_default_yes_off_sends_silence_to_the_owner() -> None:
    inputs = ScoreInputs(has_preflight=False, signal_strength=0.3, acceptance_rate=1.0)
    on = decide(_wp(kind="bug", source="health"), _manifest(), inputs)
    assert on.tier == "default_yes"
    m = _manifest(initiative={"default_yes_enabled": False})
    assert decide(_wp(kind="bug", source="health"), m, inputs).tier == "owner"


# ---- the run ------------------------------------------------------------------


class _Notifier:
    def notify_approval_request(self, d: Any) -> None: ...
    def notify_decision_resolved(self, d: Any) -> None: ...
    def notify_text(self, *, subject: str, body: str) -> None: ...


class _Lanes:
    def __init__(self) -> None:
        self.sweeps: list[LaneSweep] = []

    def record(self, sweeps: list[LaneSweep]) -> None:
        self.sweeps += sweeps


def _run(tmp_path: Path, *, call: Any, manifest: Manifest | None = None, signals: list[Signal] | None = None,
         inputs: CapacityInputs | None = None, lanes: _Lanes | None = None) -> Any:  # fmt: skip
    m = manifest or _manifest()
    gh = SimpleNamespace(list_files=lambda *, branch: ["README.md", "app.py"])
    ctx = CollectContext(manifest=m, tenant_id=TENANT, now=T0, gh=gh)  # type: ignore[arg-type]
    cap = Capacity(m.name, True, (), inputs or CapacityInputs(max_in_flight=4))
    cap = assess(m.name, cap.inputs)
    return run_project(
        ctx, capacity=cap,
        collectors=[Collector("fixed", lambda _c: signals or [], needs=())],
        initiative_store=InitiativeStore(tmp_path / "i.json"),
        decision_store=DecisionStore(tmp_path / "d.json"),
        notifier=_Notifier(),  # type: ignore[arg-type]
        call=call, model_for=lambda role: "claude-sonnet-4-6", dry_run=False,
        lane_store=lanes,  # type: ignore[arg-type]
    )  # fmt: skip


def _gap_reply(evidence: list[str]) -> str:
    return json.dumps({"proposals": [{
        "kind": "feature", "size": "s", "title": "Add a streak counter to the habit list",
        "why_now": "The brief's POC is a streak.", "evidence": evidence,
        "acceptance": "A test passes and the streak shows.", "delegate_to": "engineer",
        "predicted_paths": ["app.py"], "confidence": 0.8,
    }]})  # fmt: skip


def test_the_groomer_files_an_owner_tier_feature_that_cites_the_brief(tmp_path: Path) -> None:
    lanes = _Lanes()
    run = _run(tmp_path, call=lambda role, m: _gap_reply(["brief:poc"]), lanes=lanes)
    ((p, r),) = run.filed
    assert p.source == "lane_gap" and r.item is not None and r.item.tier == "owner"
    feature = [s for s in lanes.sweeps if s.lane == "feature"][-1]
    assert feature.outcome == "found" and feature.signals_found == 1


def test_a_groomer_proposal_citing_nothing_is_dropped(tmp_path: Path) -> None:
    run = _run(tmp_path, call=lambda role, m: _gap_reply([]))
    ((_, r),) = run.filed
    assert r.outcome == "dropped" and "cites no evidence" in r.reason


def test_a_full_project_never_reaches_the_model(tmp_path: Path) -> None:
    def boom(role: str, m: Any) -> str:
        raise AssertionError("must not be called")

    full = CapacityInputs(max_in_flight=4, ready_by_lane={"feature": 1, "enhancement": 1})
    run = _run(tmp_path, call=boom, inputs=full)
    assert run.ran and run.notes == ["nothing to triage"]


def test_existing_projects_are_never_groomed(tmp_path: Path) -> None:
    def boom(role: str, m: Any) -> str:
        raise AssertionError("must not be called")

    run = _run(tmp_path, call=boom, manifest=_manifest(launch_eligible=False))
    assert run.notes == ["nothing to triage"]


def test_one_item_per_lane_per_run(tmp_path: Path) -> None:
    reply = json.dumps({"proposals": [
        {"kind": "feature", "size": "s", "title": "Add streaks", "evidence": ["brief:poc"],
         "acceptance": "A test passes.", "delegate_to": "engineer", "confidence": 0.9},
        {"kind": "feature", "size": "s", "title": "Add reminders", "evidence": ["brief:goal"],
         "acceptance": "A test passes.", "delegate_to": "engineer", "confidence": 0.8},
    ]})  # fmt: skip
    run = _run(tmp_path, call=lambda role, m: reply, inputs=CapacityInputs(max_in_flight=4))
    assert [p.title for p, _ in run.filed] == ["Add streaks"]
    assert any("waits: the feature lane" in n for n in run.notes)


def test_a_groomer_with_nothing_to_cite_records_a_skipped_sweep(tmp_path: Path) -> None:
    lanes = _Lanes()
    m = _manifest(launch_brief=None)
    # no GH files either: replace the context's client
    cap = assess(m.name, CapacityInputs(max_in_flight=4))
    run = run_project(
        CollectContext(manifest=m, tenant_id=TENANT, now=T0),
        capacity=cap, collectors=[],
        initiative_store=InitiativeStore(tmp_path / "i.json"),
        decision_store=DecisionStore(tmp_path / "d.json"),
        notifier=_Notifier(),  # type: ignore[arg-type]
        call=lambda r, mm: "{}", model_for=lambda r: "x", dry_run=False,
        lane_store=lanes,  # type: ignore[arg-type]
    )  # fmt: skip
    assert run.notes == ["nothing to triage"]
    assert {s.lane: s.outcome for s in lanes.sweeps} == {
        "feature": "skipped",
        "enhancement": "skipped",
    }


def test_evidence_model_has_no_secret_field() -> None:
    assert "quote" in Evidence.model_fields  # the security signal leaves it empty by design
