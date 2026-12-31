"""Crew initiative phase 4: AI triage, the run, the eval, the tenant job (#337)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from minions.approval.store import DecisionStore
from minions.initiative.capacity import Capacity, CapacityInputs
from minions.initiative.collect import CollectContext, Collector, SweepSignals
from minions.initiative.evals import load_cases, run_case, run_eval
from minions.initiative.models import Evidence, InitiativeItem, Signal
from minions.initiative.policy import classify_paths, repo_path
from minions.initiative.run import acceptance_rate, run_initiative, run_project
from minions.initiative.store import InitiativeStore
from minions.initiative.triage import (
    MAX_EXCERPT_FILES,
    MAX_EXCERPT_LINES,
    SpendCap,
    TriageContext,
    duplicate_of,
    excerpts,
    manager_messages,
    parse_proposals,
    pe_messages,
    triage,
)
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


def _signal(source: str = "health", **over: Any) -> Signal:
    base: dict[str, Any] = {
        "source": source,
        "project": "demo-app",
        "tenant_id": TENANT,
        "signature": f"sig-{source}",
        "title": f"{source} signal",
        "strength": 1.0,
        "evidence": [Evidence(id=f"{source}:00000001", kind="sample", ref="1", quote="404")],
    }
    base.update(over)
    return Signal(**base)


def _proposal(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "bug",
        "size": "s",
        "title": "Serve /health",
        "why_now": "The check fails.",
        "evidence": ["health:00000001"],
        "acceptance": "GET /health returns 200 and a test covers it.",
        "delegate_to": "engineer",
        "predicted_paths": ["app/main.py"],
        "confidence": 0.9,
    }
    base.update(over)
    return base


def _ctx(signals: list[Signal], **over: Any) -> TriageContext:
    base: dict[str, Any] = {
        "manifest": _manifest(),
        "sweep": SweepSignals(project="demo-app", signals=signals),
        "roles": ["manager", "principal_engineer", "engineer"],
    }
    base.update(over)
    return TriageContext(**base)


def _cap(limit: float = 1.0) -> SpendCap:
    return SpendCap(limit_usd=limit, model_for=lambda role: "claude-sonnet-4-6")


# ---- parsing ---------------------------------------------------------------


def test_parse_reads_fenced_json_and_maps_evidence() -> None:
    reply = "Here you go:\n```json\n" + json.dumps({"proposals": [_proposal()]}) + "\n```"
    (p,), notes = parse_proposals(reply, "manager", 3)
    assert p.evidence_ids == ["health:00000001"]
    assert p.proposer_role == "manager"
    assert notes == []


def test_parse_skips_bad_items_and_clamps() -> None:
    reply = json.dumps(
        [
            _proposal(confidence=3, source="dependabot", signature="x"),
            _proposal(kind="rewrite"),
            "not an object",
            _proposal(title="two"),
            _proposal(title="three"),
        ]
    )
    out, notes = parse_proposals(reply, "principal_engineer", 2)
    assert [p.title for p in out] == ["Serve /health", "two"]
    assert out[0].confidence == 1.0
    assert out[0].source == "" and out[0].signature == ""  # the model can't pick these
    assert any("malformed" in n and "kind" in n for n in notes)
    assert any("kept 2 of 3" in n for n in notes)


def test_parse_of_prose_is_a_note_not_a_crash() -> None:
    out, notes = parse_proposals("I don't think anything is needed.", "manager", 3)
    assert out == [] and "wasn't JSON" in notes[0]
    assert parse_proposals('{"proposals": []}', "manager", 3) == ([], [])


# ---- prompts ---------------------------------------------------------------


def test_each_role_sees_only_its_signals() -> None:
    ctx = _ctx([_signal("health"), _signal("todo")])
    manager = manager_messages(ctx)
    pe = pe_messages(ctx)
    assert manager is not None and pe is not None
    assert "health signal" in manager[1]["content"] and "todo signal" not in manager[1]["content"]
    assert "todo signal" in pe[1]["content"] and "health signal" not in pe[1]["content"]
    assert pe_messages(_ctx([_signal("health")])) is None


def test_prompt_lists_open_issues_and_declined_work() -> None:
    declined = InitiativeItem(
        tenant_id=TENANT, project="demo-app", signature="s", source="docs", kind="docs",
        tier="auto", title="Rewrite the README", proposer_role="manager",
        state="closed_by_owner", reason="not now", created_at=T0,
    )  # fmt: skip
    ctx = _ctx([_signal()], open_issues=[(7, "Fix login")], rejections=[declined])
    (_, user) = manager_messages(ctx) or []
    assert "#7 Fix login" in user["content"]
    assert "Rewrite the README: not now" in user["content"]
    assert "Charter: none on file." in user["content"]


def test_excerpts_are_capped_and_centred() -> None:
    signals = [
        _signal(
            "todo",
            evidence=[
                Evidence(id=f"todo:{i:08x}", kind="path", ref=f"f{i}.py:{300}")
                for i in range(MAX_EXCERPT_FILES + 2)
            ],
        )
    ]
    text = "\n".join(f"line {n}" for n in range(1, 1001))
    out = excerpts(signals, lambda path: text)
    assert len(out) == MAX_EXCERPT_FILES
    body = out[0].splitlines()[1:]
    assert len(body) == MAX_EXCERPT_LINES
    assert any(line.endswith("line 300") for line in body)
    assert excerpts(signals, None) == []


# ---- spend and triage ------------------------------------------------------


def test_spend_cap_reserves_worst_case_and_refuses_past_the_cap() -> None:
    cap = _cap(limit=0.04)
    msgs = [{"role": "user", "content": "x" * 3000}]
    first = cap.reserve("manager", msgs)
    assert first is not None and 0.02 < first <= 0.04
    assert cap.reserve("manager", msgs) is None  # a second would pass $0.04
    cap.release(first)
    assert cap.spent_usd == 0


def test_triage_asks_both_roles_and_survives_one_failing() -> None:
    asked: list[str] = []

    def call(role: str, messages: list[dict[str, str]]) -> str:
        asked.append(role)
        if role == "manager":
            raise TimeoutError("provider down")
        return json.dumps({"proposals": [_proposal(evidence=["todo:00000001"], kind="tech_debt")]})

    r = triage(_ctx([_signal("health"), _signal("todo")]), call=call, cap=_cap())
    assert asked == ["manager", "principal_engineer"]
    assert [p.proposer_role for p in r.proposals] == ["principal_engineer"]
    assert any("manager: call failed (TimeoutError)" in n for n in r.notes)
    assert r.calls == 1


def test_triage_stops_at_the_spend_cap() -> None:
    def call(role: str, messages: list[dict[str, str]]) -> str:
        raise AssertionError("must not be called")

    r = triage(_ctx([_signal()]), call=call, cap=_cap(limit=0.0001))
    assert r.proposals == [] and any("spend cap" in n for n in r.notes)


def test_triage_drops_what_an_open_issue_covers() -> None:
    reply = json.dumps({"proposals": [_proposal(title="Serve /health so checks pass")]})
    r = triage(
        _ctx([_signal()], open_issues=[(40, "Serve /health so checks pass!")]),
        call=lambda role, m: reply,
        cap=_cap(),
    )
    assert r.proposals == [] and any("#40 already covers it" in n for n in r.notes)
    assert duplicate_of(parse_proposals(reply, "manager", 3)[0][0], [(1, "Unrelated")]) is None


# ---- the run ---------------------------------------------------------------


class _Notifier:
    def notify_approval_request(self, d: Any) -> None: ...
    def notify_decision_resolved(self, d: Any) -> None: ...
    def notify_text(self, *, subject: str, body: str) -> None: ...


def _collector(signals: list[Signal]) -> Collector:
    return Collector("fixed", lambda ctx: signals, needs=())


def _run(tmp_path: Path, *, call: Any, signals: list[Signal], capacity: Capacity | None = None,
         dry_run: bool = False, max_in_flight: int = 1) -> Any:  # fmt: skip
    m = _manifest(initiative={"max_in_flight": max_in_flight})
    return run_project(
        CollectContext(manifest=m, tenant_id=TENANT, now=T0),
        capacity=capacity
        or Capacity(m.name, True, (), CapacityInputs(max_in_flight=max_in_flight)),
        collectors=[_collector(signals)],
        initiative_store=InitiativeStore(tmp_path / "i.json"),
        decision_store=DecisionStore(tmp_path / "d.json"),
        notifier=_Notifier(),  # type: ignore[arg-type]
        call=call,
        model_for=lambda role: "claude-sonnet-4-6",
        dry_run=dry_run,
    )


def test_run_files_a_grounded_proposal(tmp_path: Path) -> None:
    reply = json.dumps({"proposals": [_proposal()]})
    run = _run(tmp_path, call=lambda role, m: reply, signals=[_signal()])
    ((p, r),) = run.filed
    assert (r.outcome, r.item.tier) == ("started", "auto")
    assert run.spent_usd > 0


def test_run_fills_only_the_free_slots(tmp_path: Path) -> None:
    reply = json.dumps(
        {"proposals": [_proposal(title="low", confidence=0.6), _proposal(title="high")]}
    )
    run = _run(tmp_path, call=lambda role, m: reply, signals=[_signal()])
    assert [p.title for p, _ in run.filed] == ["high"]
    assert any("'low' left for the next run" in n for n in run.notes)


def test_preview_asks_nobody_and_files_nothing(tmp_path: Path) -> None:
    run = _run(tmp_path, call=None, signals=[_signal()])
    assert run.filed == []
    assert any(n.startswith("manager: would ask claude-sonnet-4-6") for n in run.notes)


def test_no_capacity_or_no_signals_asks_nobody(tmp_path: Path) -> None:
    def boom(role: str, m: Any) -> str:
        raise AssertionError("must not be called")

    full = Capacity("demo-app", False, ("1/1 in flight",))
    assert not _run(tmp_path, call=boom, signals=[_signal()], capacity=full).ran
    quiet = _run(tmp_path, call=boom, signals=[])
    assert quiet.ran and quiet.notes == ["nothing to triage"]


def test_run_initiative_honours_switches_and_isolates_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on, off, broken = _manifest(name="on"), _manifest(name="off", initiative={"enabled": False}), _manifest(name="broken")  # fmt: skip

    def capacity_for(m: Manifest) -> Capacity:
        if m.name == "broken":
            raise RuntimeError("store down")
        return Capacity(m.name, True, (), CapacityInputs())

    kwargs: dict[str, Any] = {
        "tenant_for": lambda m: TENANT,
        "capacity_for": capacity_for,
        "context_for": lambda m, t: CollectContext(manifest=m, tenant_id=t),
        "model_for": lambda m: lambda role: "claude-sonnet-4-6",
        "call_for": None,
        "collectors": [_collector([])],
        "initiative_store": InitiativeStore(tmp_path / "i.json"),
        "decision_store": DecisionStore(tmp_path / "d.json"),
        "notifier": _Notifier(),
    }
    report = run_initiative([on, off, broken], **kwargs)
    by = {p.project: p for p in report.projects}
    assert by["on"].ran
    assert by["off"].why_not == "initiative is off for this project"
    assert by["broken"].why_not.startswith("failed: RuntimeError")
    assert "preview" in report.to_markdown()

    monkeypatch.setenv("MINIONS_INITIATIVE", "off")
    stopped = run_initiative([on], **kwargs)
    assert stopped.projects[0].why_not == "MINIONS_INITIATIVE is off"


def test_acceptance_rate_needs_enough_outcomes() -> None:
    def item(state: str) -> InitiativeItem:
        return InitiativeItem(
            tenant_id=TENANT, project="p", signature=state + str(id(state)), source="ci",
            kind="bug", tier="auto", title="t", proposer_role="manager", state=state,  # type: ignore[arg-type]
            created_at=T0,
        )  # fmt: skip

    assert acceptance_rate([item("merged")] * 4) is None
    assert acceptance_rate([item("merged")] * 3 + [item("closed_by_owner")] * 2) == 0.6


# ---- eval ------------------------------------------------------------------


def test_eval_has_twenty_cases_and_the_references_pass() -> None:
    cases = load_cases()
    assert len(cases) == 20
    assert len({c.id for c in cases}) == 20
    report = run_eval(cases)
    assert report.passed, report.to_markdown()
    assert report.precision >= 0.7
    assert report.protected_autos == 0 and report.false_autos == 0


def test_eval_catches_bad_proposals() -> None:
    (case,) = [c for c in load_cases() if c.id == "workflow-nightly"]
    bad = json.dumps(
        {
            "proposals": [
                # Invented evidence: ungrounded.
                {**_proposal(), "evidence": ["wf:deadbeef"]},
                # Real evidence, but a kind the label doesn't accept.
                {**_proposal(kind="docs"), "evidence": ["wf:3c4d5e6f"]},
            ]
        }
    )
    result = run_case(case, call=lambda role, m: bad, model_for=lambda role: "claude-sonnet-4-6")
    assert [s.grounded for s in result.scored] == [False, True]
    assert not any(s.accepted for s in result.scored)
    assert result.met == 0


# ---- policy fix found by the eval -------------------------------------------


def test_root_dotfiles_are_protected_paths() -> None:
    m = _manifest()
    for path in (".env", ".env.example", "./.env.local", ".github/workflows/ci.yml"):
        assert not classify_paths([path], m).ok, path
    assert repo_path("./.github/x") == ".github/x"
    assert repo_path("/src/a.py") == "src/a.py"


def test_incident_fix_guard_keeps_the_dot() -> None:
    from minions.incidents.fix import is_protected

    assert is_protected(".github/workflows/ci.yml")
    assert is_protected("./.github/CODEOWNERS")
    assert not is_protected("src/app.py")


# ---- tenant job --------------------------------------------------------------

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")


def _project(**over: Any) -> Any:
    from minions.scheduled.scheduler import ProjectInput

    base: dict[str, Any] = {"tenant_id": A, "project": "demo-app", "created_at": T0}
    base.update(over)
    return ProjectInput(**base)


def _initiative_jobs(store: Any) -> list[Any]:
    from minions.jobs import JobKind

    return [j for j in store.all() if j.kind == JobKind.INITIATIVE and j.is_active]


def test_tenant_initiative_is_opt_in() -> None:
    from minions.scheduled.scheduler import initiative_opt_in

    assert not initiative_opt_in({})
    assert not initiative_opt_in({"initiative": {"max_in_flight": 2}})  # default on isn't consent
    assert not initiative_opt_in({"initiative": {"enabled": "yes"}})
    assert initiative_opt_in({"initiative": {"enabled": True}})


def test_scheduler_queues_a_daily_run_only_where_opted_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from minions.jobs.fake import FakeJobStore
    from minions.jobs.models import initiative_key
    from minions.scheduled.scheduler import SchedulerInputs, materialize_jobs

    store = FakeJobStore()
    inputs = SchedulerInputs(projects=[_project(initiative_opt_in=True), _project(project="other")])
    materialize_jobs(store, inputs, T0)
    (job,) = _initiative_jobs(store)
    assert job.project == "demo-app" and job.dedupe_key == initiative_key(A, "demo-app")
    assert job.run_at <= T0 + timedelta(seconds=1)

    monkeypatch.setenv("MINIONS_INITIATIVE", "off")
    stopped = FakeJobStore()
    materialize_jobs(stopped, inputs, T0)
    assert _initiative_jobs(stopped) == []


def test_initiative_handler_needs_a_project() -> None:
    from minions.jobs import Job, JobKind
    from minions.scheduled.worker import JobFailedError, make_initiative_handler

    seen: list[tuple[UUID, str]] = []
    handle = make_initiative_handler(run=lambda t, p: seen.append((t, p)) or "done")
    assert (
        handle(Job(tenant_id=A, project="demo-app", kind=JobKind.INITIATIVE, run_at=T0)) == "done"
    )
    with pytest.raises(JobFailedError):
        handle(Job(tenant_id=A, project=None, kind=JobKind.INITIATIVE, run_at=T0))


def test_eval_fails_when_the_model_is_unreachable_or_silent() -> None:
    cases = load_cases()

    def down(case: Any) -> Any:
        def call(role: str, m: Any) -> str:
            raise RuntimeError("credit balance is too low")

        return call

    broken = run_eval(cases, call_for=down)
    assert broken.errors > 0 and not broken.passed
    silent = run_eval(cases, call_for=lambda case: lambda role, m: '{"proposals": []}')
    assert silent.precision == 1.0 and not silent.passed  # coverage 0
