"""company-knowledge K-4: the retro at the terminal close receipt.

One retro per sprint window, written once and frozen; every line and lesson
candidate cites a receipt; at most five candidates per seat. A retro failure
never holds the close: it reads ``pending`` and, after the retries,
``unverified``. Late feedback and fulfillments are addenda, one per source
revision. Projects outside the cohort get nothing.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.retro.build import (
    MergeInput,
    OwnerAnswer,
    PreflightInput,
    RetroInputs,
    RevertInput,
    RunInput,
    build_lessons,
    build_lines,
)
from minions.retro.hook import CloseRetro
from minions.retro.live import (
    drift_for_plan,
    inputs_from,
    owner_answer_from,
    scope_for_manifest,
)
from minions.retro.model import MAX_LESSONS_PER_SEAT, MAX_RETRIES, Addendum, RetroScope, addendum_id
from minions.retro.store import RetroStore
from minions.sprint_audit import close_pass as cp
from minions.sprint_audit.floor import FloorResult
from minions.sprints.window import SprintWindow

T = "11111111-1111-1111-1111-111111111111"
T2 = "22222222-2222-2222-2222-222222222222"
P = "33333333-3333-3333-3333-333333333333"
P2 = "44444444-4444-4444-4444-444444444444"
START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
WINDOW = SprintWindow(START, START + timedelta(hours=1))


def decision(n: int = 1, *, tenant: str = T, project: str = "go-tally") -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project=project, title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=DecisionStatus.EXECUTED, sprint_number=n,
        tenant_id=tenant, proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=START, resolved_at=START,
    )  # fmt: skip


def scope(d: Decision, *, project_id: str = P, generation: int = 1) -> RetroScope:
    return RetroScope(
        tenant_id=str(d.tenant_id), project_id=project_id, project=d.project,
        generation=generation, decision_id=str(d.id), window_start=WINDOW.start,
    )  # fmt: skip


def stages() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in cp.STAGES:

        def make(name: str = name) -> Any:
            def fn(ctx: cp.CloseContext) -> cp.StageResult:
                ids = (cp.lead_snapshot_id(ctx.decision.id, 0),) if name == "lead" else ()
                return cp.StageResult(outcome="evaluated", written_ids=ids + (f"{name}-rec",))

            return fn

        out[name] = make()
    return out


def floor_receipt_for(ctx: cp.CloseContext) -> cp.TerminalReceipt:
    floor = FloorResult(
        crew_ready=1, merged=0, waiting_on_owner=1, target=2, basis="crew_ready",
        verdict="below_floor", ready_prs=(7,), merged_prs=(),
    )  # fmt: skip
    return cp.build_terminal_receipt(
        decision=ctx.decision, window=ctx.window, floor=floor, tasks=[], prs=[], now=ctx.now
    )


SIMPLE = RetroInputs(
    terminal_receipt_id="term-1",
    runs=(RunInput(receipt_id="run:a", task_id="a", state="merged"),),
    merges=(MergeInput(pr_number=7, receipt_id="terminal:term-1#pr:7", merge_sha="m7"),),
    floor_ids=("stage:floor:x",),
    sources={"runs": "read"},
)


class World:
    """A close pass with an in-memory terminal store and a JSON retro store."""

    def __init__(
        self,
        tmp: Path,
        *,
        enabled: bool = True,
        inputs: Any = None,
        answers: list[OwnerAnswer | None] | None = None,
    ) -> None:
        self.store = RetroStore(tmp / "retros.json")
        self.answers = answers if answers is not None else [None]
        self.inputs_calls = 0
        self._inputs = inputs

        def scope_for(d: Decision, _w: Any) -> tuple[RetroScope | None, str]:
            return (scope(d), "") if enabled else (None, "not_enabled")

        def inputs_for(_ctx: Any, _r: Any, _s: RetroScope, _st: Any) -> RetroInputs:
            self.inputs_calls += 1
            if callable(self._inputs):
                return self._inputs()  # type: ignore[no-any-return]
            return SIMPLE

        self.lead_fails = False
        self.hook = CloseRetro(
            store_for=lambda: self.store,
            scope_for=scope_for,
            inputs_for=inputs_for,
            drift_for=lambda _d, _s: {"state": "not_pinned"},
            owner_answer_for=lambda _d: self.answers[-1],
        )
        self.deps = cp.CloseDeps(
            receipts=cp.InMemoryReceiptStore(),
            claims=cp.InMemoryClaimStore(),
            terminal=cp.InMemoryTerminalStore(),
            stages={**stages(), "lead": self._lead},
            terminal_receipt_for=floor_receipt_for,
            retro=self.hook,
        )

    def _lead(self, ctx: cp.CloseContext) -> cp.StageResult:
        if self.lead_fails:
            raise RuntimeError("lead down")
        return cp.StageResult(
            outcome="evaluated", written_ids=(cp.lead_snapshot_id(ctx.decision.id, 0),)
        )

    def visit(self, d: Decision, when: datetime, which: str = "terminal") -> cp.VisitReport:
        return cp.run_close_visit(
            deps=self.deps, decisions=[d], visit=which, now=when, window_for=lambda _d: WINDOW
        )

    def terminal(self, d: Decision) -> cp.TerminalReceipt | None:
        return self.deps.terminal.terminal_for(
            tenant_id=T, project=d.project, decision_id=str(d.id)
        )


AFTER = WINDOW.end + timedelta(minutes=5)


# ---- the builder -------------------------------------------------------------


def test_every_line_and_lesson_cites_a_receipt() -> None:
    inputs = RetroInputs(
        terminal_receipt_id="t",
        runs=(
            RunInput(receipt_id="run:1", task_id="1", state="skipped", reason_code="no_allowed_changes"),
            RunInput(receipt_id="", task_id="2", state="skipped", reason_code="no_allowed_changes"),
            RunInput(receipt_id="run:3", task_id="3", state="skipped", reason_code="preflight_failed"),
        ),
        merges=(MergeInput(pr_number=1, receipt_id=""),),
        preflight=(PreflightInput(receipt_id="run:3"),),
        reverts=(RevertInput(pr_number=4, receipt_id="deploy:9"),),
    )  # fmt: skip
    lines = build_lines(inputs)
    lessons = build_lessons(inputs)
    assert lines and all(ln.receipt_ids for ln in lines)
    assert lessons and all(c.receipt_ids for c in lessons)
    # The merge with no receipt id is not written.
    assert not any("sprint window" in ln.text for ln in lines)
    # The run with no receipt id is neither cited nor counted.
    assert all("" not in ln.receipt_ids for ln in lines)
    skipped = [ln for ln in lines if "no_allowed_changes" in ln.text]
    assert [ln.text.split()[0] for ln in skipped] == ["1"]


def test_at_most_five_lesson_candidates_per_seat_most_frequent_first() -> None:
    runs = []
    for i, code in enumerate(["a", "b", "c", "d", "e", "f", "g"]):
        for j in range(i + 1):
            runs.append(
                RunInput(
                    receipt_id=f"run:{code}{j}", task_id=None, state="skipped", reason_code=code
                )
            )
    lessons = build_lessons(RetroInputs(terminal_receipt_id="t", runs=tuple(runs)))
    engineer = [c for c in lessons if c.seat == "engineer"]
    assert len(engineer) == MAX_LESSONS_PER_SEAT
    assert [c.cause for c in engineer] == ["skip:g", "skip:f", "skip:e", "skip:d", "skip:c"]


def test_lessons_are_deterministic() -> None:
    inputs = RetroInputs(
        terminal_receipt_id="t",
        runs=(
            RunInput(receipt_id="run:2", task_id=None, state="skipped", reason_code="x"),
            RunInput(receipt_id="run:1", task_id=None, state="skipped", reason_code="x"),
        ),
    )
    assert build_lessons(inputs) == build_lessons(inputs)
    assert build_lessons(inputs)[0].receipt_ids == ["run:1", "run:2"]


# ---- the store -----------------------------------------------------------------


def test_failures_read_pending_then_unverified_after_the_retries(tmp_path: Path) -> None:
    store = RetroStore(tmp_path / "r.json")
    s = scope(decision())
    for attempt in range(1, MAX_RETRIES + 1):
        r = store.fail(s, "term", "Boom", START)
        assert r.status == "pending" and r.attempts == attempt
    r = store.fail(s, "term", "Boom", START)
    assert r.status == "unverified" and r.attempts == MAX_RETRIES + 1
    # Final: neither a later failure nor a later write changes it.
    assert store.fail(s, "term", "Boom", START).attempts == MAX_RETRIES + 1


def test_a_written_retro_is_never_rewritten(tmp_path: Path) -> None:
    store = RetroStore(tmp_path / "r.json")
    hook_world = World(tmp_path)
    d = decision()
    hook_world.visit(d, AFTER)
    first = hook_world.store.get(scope(d).retro_id)
    assert first is not None and first.status == "written"
    again = hook_world.store.write(first.model_copy(update={"lines": []}))
    assert again == first
    assert store.get(scope(d).retro_id) is None  # a separate file is untouched


def test_the_same_addendum_source_revision_is_kept_once(tmp_path: Path) -> None:
    w = World(tmp_path)
    d = decision()
    w.visit(d, AFTER)
    rid = scope(d).retro_id
    a = Addendum(
        id=addendum_id(rid, "correction", "ref", "rev1"), retro_id=rid, tenant_id=T,
        project_id=P, source_kind="correction", source_ref="ref", source_revision="rev1",
    )  # fmt: skip
    assert w.store.put_addendum(a) is not None
    assert w.store.put_addendum(a) is None
    assert len(w.store.addenda_for(rid)) == 1


# ---- at the terminal close -------------------------------------------------------


def test_the_terminal_visit_twice_writes_one_retro(tmp_path: Path) -> None:
    w = World(tmp_path)
    d = decision()
    r1 = w.visit(d, AFTER)
    r2 = w.visit(d, AFTER + timedelta(minutes=10), "grace")
    assert r1.retros == [f"{d.id}:written"]
    assert r2.retros == [f"{d.id}:written"]
    assert w.inputs_calls == 1  # built once, never rebuilt
    retro = w.store.get(scope(d).retro_id)
    assert retro is not None and retro.terminal_receipt_id == w.terminal(d).id  # type: ignore[union-attr]
    assert all(ln.receipt_ids for ln in retro.lines)


def test_a_failing_retro_never_holds_the_close(tmp_path: Path) -> None:
    def boom() -> RetroInputs:
        raise RuntimeError("inputs unreadable")

    w = World(tmp_path, inputs=boom)
    d = decision()
    report = w.visit(d, AFTER)
    receipt = w.terminal(d)
    assert receipt is not None and receipt.kind == "floor"
    assert report.retros == [f"{d.id}:pending"]
    # Later close-path visits retry; after the retries it reads unverified.
    for i in range(MAX_RETRIES):
        last = w.visit(d, AFTER + timedelta(hours=i + 1), "grace")
    assert last.retros == [f"{d.id}:unverified"]
    retro = w.store.get(scope(d).retro_id)
    assert retro is not None and retro.status == "unverified"
    assert retro.attempts == MAX_RETRIES + 1
    # The terminal receipt is unchanged by any of it.
    assert w.terminal(d) == receipt


def test_a_raising_hook_never_takes_down_the_close(tmp_path: Path) -> None:
    class Broken:
        def at_close(self, *_a: Any, **_k: Any) -> str:
            raise RuntimeError("hook down")

    w = World(tmp_path)
    w.deps.retro = Broken()
    d = decision()
    report = w.visit(d, AFTER)
    assert w.terminal(d) is not None
    assert report.retros == [f"{d.id}:error"]


def test_a_pending_retro_is_written_on_a_later_visit(tmp_path: Path) -> None:
    calls = {"n": 0}

    def flaky() -> RetroInputs:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("once")
        return SIMPLE

    w = World(tmp_path, inputs=flaky)
    d = decision()
    assert w.visit(d, AFTER).retros == [f"{d.id}:pending"]
    assert w.visit(d, AFTER + timedelta(hours=1), "grace").retros == [f"{d.id}:written"]
    retro = w.store.get(scope(d).retro_id)
    assert retro is not None and retro.status == "written" and retro.attempts == 1


def test_a_disabled_project_gets_no_retro(tmp_path: Path) -> None:
    w = World(tmp_path, enabled=False)
    d = decision()
    report = w.visit(d, AFTER)
    assert w.terminal(d) is not None
    assert report.retros == [f"{d.id}:disabled:not_enabled"]
    assert not (tmp_path / "retros.json").exists()


def test_no_retro_hook_leaves_the_close_as_it_was(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.deps.retro = None
    d = decision()
    report = w.visit(d, AFTER)
    assert w.terminal(d) is not None and report.retros == []


# ---- late feedback and fulfillments ------------------------------------------------


def answer(rev: str, at: datetime, thumbs: dict[str, str] | None = None) -> OwnerAnswer:
    return OwnerAnswer(
        receipt_id="question:q1", revision=rev, thumbs=thumbs or {"a": "down"}, answered_at=at
    )


def test_an_owner_answer_after_close_is_an_addendum_and_the_retro_is_frozen(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    d = decision()
    w.visit(d, AFTER)
    rid = scope(d).retro_id
    frozen = w.store.get(rid)
    w.answers.append(answer("r1", AFTER + timedelta(hours=2)))
    assert w.visit(d, AFTER + timedelta(hours=3), "grace").retros == [f"{d.id}:written+1"]
    # The same revision delivered again: still one addendum.
    assert w.visit(d, AFTER + timedelta(hours=4), "grace").retros == [f"{d.id}:written"]
    addenda = w.store.addenda_for(rid)
    assert [a.source_kind for a in addenda] == ["owner_answer"]
    assert w.store.get(rid) == frozen
    # A new revision of the answer appends a new addendum.
    w.answers.append(answer("r2", AFTER + timedelta(hours=5), {"a": "up"}))
    w.visit(d, AFTER + timedelta(hours=6), "grace")
    assert [a.source_revision for a in w.store.addenda_for(rid)] == ["r1", "r2"]


def test_an_owner_answer_by_close_is_in_the_retro_not_an_addendum(tmp_path: Path) -> None:
    w = World(tmp_path, answers=[answer("r1", START + timedelta(minutes=30))])
    d = decision()
    w.visit(d, AFTER)
    retro = w.store.get(scope(d).retro_id)
    assert retro is not None and retro.owner_answer_revision == "r1"
    assert any("thumbs down" in ln.text for ln in retro.lines)
    assert any(c.cause == "owner_thumbs_down" for c in retro.lessons)
    w.visit(d, AFTER + timedelta(hours=1), "grace")
    assert w.store.addenda_for(retro.id) == []


def test_a_late_fulfillment_is_one_addendum(tmp_path: Path) -> None:
    w = World(tmp_path)
    d = decision()
    w.visit(d, AFTER)
    receipt = w.terminal(d)
    assert receipt is not None
    late = cp.Fulfillment(
        tenant_id=T, project=d.project, decision_id=str(d.id), pr_number=7,
        head_at_merge="head-abc", merge_sha="merge-abc", merged_at=AFTER + timedelta(hours=1),
        terminal_receipt_id=receipt.id,
    )  # fmt: skip
    w.deps.late_merges_for = lambda _d, _r: [late]
    w.visit(d, AFTER + timedelta(days=1), "grace")
    w.visit(d, AFTER + timedelta(days=2), "grace")
    addenda = w.store.addenda_for(scope(d).retro_id)
    assert [(a.source_kind, a.source_ref) for a in addenda] == [("fulfillment", "pr:7")]
    assert w.terminal(d) == receipt


# ---- scope, inputs and drift ---------------------------------------------------------


class _Ref:
    def __init__(self, tenant: str, project: str, generation: int = 1) -> None:
        self.tenant_id, self.project_id, self.generation = tenant, project, generation


class _Canonical:
    def __init__(self, ref: _Ref) -> None:
        self.ref = ref


class _Plan:
    def __init__(self, knowledge: dict[str, Any] | None) -> None:
        self.knowledge = knowledge


def pin(generation: int = 1, **over: Any) -> dict[str, Any]:
    base = {
        "enabled": True, "tenant_id": T, "project_id": P, "generation": generation,
        "baseline_id": "b1", "version": 1,
    }  # fmt: skip
    return {**base, **over}


def pinned(d: Decision, knowledge: dict[str, Any] | None) -> Decision:
    object.__setattr__(d, "structured_plan", _Plan(knowledge))
    return d


def resolver(generation: int = 1, tenant: str = T, project: str = P) -> Any:
    return lambda _m: (_Canonical(_Ref(tenant, project, generation)), "")


ON = lambda *_: (True, "")  # noqa: E731


def test_scope_needs_the_cohort_and_the_plans_own_pin() -> None:
    d = pinned(decision(), pin())
    s, why = scope_for_manifest(object(), d, WINDOW, resolve=resolver(), enabled=ON)
    assert s is not None and (s.project_id, s.generation) == (P, 1) and why == ""
    off = scope_for_manifest(
        object(), d, WINDOW, resolve=resolver(), enabled=lambda *_: (False, "")
    )
    assert off == (None, "not_enabled")
    other = scope_for_manifest(object(), d, WINDOW, resolve=resolver(tenant=T2), enabled=ON)
    assert other == (None, "tenant_mismatch")
    assert scope_for_manifest(None, d, WINDOW)[0] is None
    unpinned = pinned(decision(), None)
    assert scope_for_manifest(object(), unpinned, WINDOW, resolve=resolver(), enabled=ON) == (
        None,
        "not_pinned",
    )
    foreign = pinned(decision(), pin(project_id=P2))
    assert scope_for_manifest(object(), foreign, WINDOW, resolve=resolver(), enabled=ON) == (
        None,
        "pin_other_scope",
    )


def test_a_repo_replacement_never_moves_old_evidence_to_the_new_generation() -> None:
    d = pinned(decision(), pin(generation=1))
    s, _ = scope_for_manifest(object(), d, WINDOW, resolve=resolver(generation=2), enabled=ON)
    assert s is not None and s.generation == 1
    assert drift_for_plan(pin(generation=1), s, _Current("b1", 1), 2)["state"] == (
        "generation_changed"
    )


def test_same_project_name_in_two_tenants_never_share_a_retro() -> None:
    a, b = decision(tenant=T), decision(tenant=T2)
    sa = scope(a, project_id=P)
    sb = RetroScope(
        tenant_id=T2, project_id=P2, project=b.project, generation=1,
        decision_id=str(b.id), window_start=WINDOW.start,
    )  # fmt: skip
    assert sa.project == sb.project and sa.retro_id != sb.retro_id


def test_a_cohort_env_that_is_off_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_INTELLIGENCE_COHORT", f"{T}:{P}")
    monkeypatch.setenv("MINIONS_INTELLIGENCE_REFRESH", "off")
    d = pinned(decision(), pin())
    assert scope_for_manifest(object(), d, WINDOW, resolve=resolver())[0] is None
    monkeypatch.setenv("MINIONS_INTELLIGENCE_REFRESH", "on")
    assert scope_for_manifest(object(), d, WINDOW, resolve=resolver())[0] is not None


class _Run:
    def __init__(self, d: Decision, **kw: Any) -> None:
        self.decision_id = str(d.id)
        self.tenant_id = d.tenant_id
        self.project = kw.pop("project", d.project)
        self.task_id = kw.pop("task_id", "t1")
        self.skipped = kw.pop("skipped", False)
        self.skip_reason_code = kw.pop("code", None)
        self.pr_state = kw.pop("pr_state", None)
        self.merged_at = kw.pop("merged_at", None)
        self.completed_at = kw.pop("completed_at", START + timedelta(minutes=10))


CUTOFF = WINDOW.end


class _Receipt:
    def __init__(self, prs: list[dict[str, Any]]) -> None:
        self.id = "term-1"
        self.prs = prs
        self.cutoff = CUTOFF


class _Deploy:
    def __init__(self, merge_sha: str, pr: int, revert: str | None) -> None:
        self.id = uuid4()
        self.merge_sha, self.pr_number, self.revert_decision_id = merge_sha, pr, revert


def stage_receipt(stage: str, outcome: str = "evaluated", ids: tuple[str, ...] = ("x",)) -> Any:
    return cp.StageReceipt(
        tenant_id=T, project="go-tally", decision_id="d", window_start=WINDOW.start,
        window_end=WINDOW.end, phase="terminal", stage=stage, outcome=outcome,
        written_ids=list(ids), created_at=CUTOFF,
    )  # fmt: skip


def test_inputs_are_this_projects_runs_as_of_the_cutoff() -> None:
    d = decision()
    runs = [
        _Run(d, task_id="a", skipped=True, code="preflight_failed"),
        _Run(d, task_id="b", pr_state="merged", merged_at=START + timedelta(minutes=30)),
        _Run(d, task_id="c", pr_state="merged", merged_at=CUTOFF + timedelta(hours=1)),
        _Run(d, task_id="d", pr_state="open"),
        _Run(d, task_id="e", skipped=True, code="x", completed_at=CUTOFF + timedelta(hours=2)),
        _Run(d, task_id="f", skipped=True, code="x", project="other-project"),
    ]
    other_tenant = _Run(decision(tenant=T2), task_id="g", skipped=True, code="x")
    other_tenant.decision_id = str(d.id)
    got = inputs_from(
        decision=d,
        receipt=_Receipt([]),
        runs=[*runs, other_tenant],
        stages={"floor": stage_receipt("floor"), "lead": stage_receipt("lead", "failed")},
        deployments=[],
    )
    states = {r.task_id: r.state for r in got.runs}
    assert states == {"a": "skipped", "b": "merged", "c": "open", "d": "unverified"}
    assert got.sources["runs_after_close"] == "1" and got.sources["runs"] == "partial"
    assert [p.receipt_id for p in got.preflight] == [r.receipt_id for r in got.runs[:1]]
    # The floor cites its real receipt; a failed lead is not cited.
    assert got.floor_ids and got.floor_ids[0].startswith("stage:") and got.lead_ids == []
    assert got.sources["lead"] == "unverified" and got.sources["floor"] == "evaluated"


def test_a_proposed_rollback_is_not_a_revert() -> None:
    d = decision()
    receipt = _Receipt([{"pr_number": 7, "merge_sha": "m7"}])
    deploys = [_Deploy("m7", 7, "rv1"), _Deploy("m7", 7, "rv1"), _Deploy("m8", 7, "rv2")]
    proposed = inputs_from(
        decision=d, receipt=receipt, runs=[], stages={}, deployments=deploys,
        revert_state_for=lambda *_: "proposed",
    )  # fmt: skip
    assert [(r.pr_number, r.state) for r in proposed.reverts] == [(7, "proposed")]
    assert not any("reverted" in ln.text for ln in build_lines(proposed))
    assert any("proposed" in ln.text for ln in build_lines(proposed))
    assert not any(c.cause == "revert" for c in build_lessons(proposed))
    merged = inputs_from(
        decision=d, receipt=receipt, runs=[], stages={}, deployments=deploys,
        revert_state_for=lambda *_: "merged",
    )  # fmt: skip
    assert any("reverted" in ln.text for ln in build_lines(merged))
    assert [c.cause for c in build_lessons(merged)] == ["revert"]
    no_sha = inputs_from(
        decision=d, receipt=_Receipt([{"pr_number": 7, "merge_sha": None}]), runs=[],
        stages={}, deployments=deploys,
    )  # fmt: skip
    assert no_sha.sources["reverts"] == "unverified" and no_sha.reverts == []
    unreadable = inputs_from(
        decision=d, receipt=receipt, runs=[], stages={}, deployments=None,
    )  # fmt: skip
    assert unreadable.sources["reverts"] == "unverified"


class _Current:
    def __init__(self, baseline: str, version: int) -> None:
        self.baseline_id, self.version = baseline, version


def test_drift_compares_the_pinned_version_with_the_current_one() -> None:
    s = scope(decision())
    assert drift_for_plan(None, s, None) == {"state": "not_pinned"}
    assert drift_for_plan({"enabled": False}, s, None)["state"] == "not_pinned"
    assert drift_for_plan(pin(), s, _Current("b1", 1))["state"] == "none"
    assert drift_for_plan(pin(), s, _Current("b2", 2))["state"] == "drifted"
    assert drift_for_plan(pin(), s, None)["state"] == "unknown"
    assert drift_for_plan(pin(), s, RuntimeError("down"))["state"] == "unknown"
    assert drift_for_plan(pin(), s, _Current("b1", 1), 1)["state"] == "none"
    assert drift_for_plan(pin(project_id=P2), s, _Current("b1", 1))["state"] == "other_scope"


class _Q:
    def __init__(
        self, d: Decision, at: datetime, thumbs: dict[str, str], project: str | None = None
    ) -> None:
        self.id = uuid4()
        self.project = project or d.project
        self.related_decision_id = d.id
        self.answered_at = at
        self.kind = "sprint_review"
        self.status = "answered"
        self.model_extra = {"parsed_answer": {"thumbs": thumbs}}
        self.approval_revision = None
        self.filed_snapshot = None


def test_owner_answer_is_scoped_to_this_project_and_its_orders() -> None:
    d = decision()
    q = _Q(d, START, {"a": "up", "not-mine": "down"})
    first = owner_answer_from([q], d, {"a"})
    assert first is not None and first.thumbs == {"a": "up"}
    assert owner_answer_from([q], d, {"a"}) == first
    q.model_extra = {"parsed_answer": {"thumbs": {"a": "down"}}}
    q.answered_at = START + timedelta(minutes=1)
    second = owner_answer_from([q], d, {"a"})
    assert second is not None and second.revision != first.revision
    assert owner_answer_from([q], decision(2), {"a"}) is None
    elsewhere = _Q(d, START, {"a": "down"}, project="other-project")
    assert owner_answer_from([elsewhere], d, {"a"}) is None
    # An answer with no thumbs for this sprint's orders is still read once.
    none_mine = owner_answer_from([_Q(d, START, {"zzz": "down"})], d, {"a"})
    assert none_mine is not None and none_mine.thumbs == {}


# ---- the frozen boundary and reachability -----------------------------------------------


def test_the_retro_waits_for_the_terminal_lead(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.lead_fails = True
    d = decision()
    report = w.visit(d, AFTER)
    assert w.terminal(d) is not None
    assert report.retros == [f"{d.id}:waiting_for_lead"]
    assert w.store.get(scope(d).retro_id) is None
    w.lead_fails = False
    assert w.visit(d, AFTER + timedelta(hours=1), "grace").retros == [f"{d.id}:written"]


def test_an_unavailable_store_never_fails_the_close(tmp_path: Path) -> None:
    w = World(tmp_path)

    def no_store() -> Any:
        raise RuntimeError("factory down")

    w.hook.store_for = no_store
    d = decision()
    report = w.visit(d, AFTER)
    assert w.terminal(d) is not None
    assert report.retros == [f"{d.id}:store_unavailable"]


def test_no_cohort_builds_no_retro_hook_and_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.scheduled import sprint_close as sc

    monkeypatch.delenv("MINIONS_INTELLIGENCE_COHORT", raising=False)

    def forbidden() -> Any:
        raise AssertionError("store built without a cohort")

    monkeypatch.setattr("minions.retro.store_factory.make_retro_store", forbidden)
    assert (
        sc._close_retro(
            manifests_by_key={},
            engineer_runs_store=None,
            questions=[],
            tasks_for=None,
            decision_store=None,
        )  # fmt: skip
        is None
    )


def test_retro_due_keys_reach_pending_end_only_and_late_answer_closes() -> None:
    from minions.jobs.models import sprint_close_key
    from minions.scheduled.scheduler import retro_due_keys

    now = START + timedelta(days=40)
    d1, d2, d3, d4, d5 = (str(uuid4()) for _ in range(5))
    grace = lambda d: sprint_close_key(T, "go-tally", d, "grace")  # noqa: E731
    rows = [
        (T, "go-tally", d1, "pending", None),  # end-only close: grace never ran
        (T, "go-tally", d2, "pending", None),  # retried 10 minutes ago
        (T, "go-tally", d3, "written", now - timedelta(days=30)),  # day-30 late answer
        (T, "go-tally", d4, "written", now - timedelta(days=30)),  # too old, no answer
        (T, "go-tally", d5, "unverified", None),
    ]
    jobs = [
        (grace(d2), now - timedelta(minutes=10), 1),
        (grace(d3), now - timedelta(hours=2), 1),
        (grace(d4), now - timedelta(days=29), 1),
    ]
    answers = {d3: ("r1", now - timedelta(hours=3))}
    assert retro_due_keys(rows, answers, jobs, now) == {grace(d1), grace(d3)}
    # A grace visit that finished without storing the addendum does not
    # count as applied: once the retry gap passes it is owed again.
    jobs.append((grace(d3), now, 2))
    assert grace(d3) not in retro_due_keys(rows, answers, jobs, now)
    later = now + timedelta(hours=2)
    assert grace(d3) in retro_due_keys(rows, answers, jobs, later)
    # Only the exact revision applies it.
    assert grace(d3) not in retro_due_keys(rows, answers, jobs, later, applied={d3: {"r1"}})


def test_an_addendum_for_an_older_answer_never_applies_a_newer_one() -> None:
    from minions.jobs.models import sprint_close_key
    from minions.scheduled.scheduler import retro_due_keys

    now = START + timedelta(days=31)
    d = str(uuid4())
    key = sprint_close_key(T, "go-tally", d, "grace")
    rows = [(T, "go-tally", d, "written", START)]
    # r1 was read, r2 answered a minute later, and r1's addendum stored after r2.
    answers = {d: ("r2", now - timedelta(hours=3))}
    jobs = [(key, now - timedelta(hours=2), 3)]
    assert retro_due_keys(rows, answers, jobs, now, applied={d: {"r1"}}) == {key}
    assert retro_due_keys(rows, answers, jobs, now, applied={d: {"r1", "r2"}}) == set()
    # The answer included in the retro at close is applied too.
    assert retro_due_keys(rows, {d: ("r0", now)}, jobs, now, applied={d: {"r0"}}) == set()


def test_the_hook_and_the_scheduler_compute_the_same_answer_revision() -> None:
    from minions.retro.model import answer_revision

    d = decision()
    q = _Q(d, START, {"a": "up"})
    got = owner_answer_from([q], d, {"a"})
    assert got is not None and got.revision == answer_revision(str(q.id), START)
    # The scheduler parses the stored text form of the same time.
    parsed = datetime.fromisoformat(START.isoformat().replace("+00:00", "Z"))
    assert answer_revision(str(q.id), parsed) == got.revision


def test_a_close_with_no_retro_row_is_retried_a_bounded_number_of_times() -> None:
    from minions.jobs.models import sprint_close_key
    from minions.scheduled.scheduler import RETRO_MISSING_MAX, retro_due_keys

    now = START + timedelta(days=3)
    d, old = str(uuid4()), str(uuid4())
    key = sprint_close_key(T, "go-tally", d, "grace")
    missing = [(T, "go-tally", d, START), (T, "go-tally", old, START - timedelta(days=30))]
    assert retro_due_keys([], {}, [], now, missing=missing) == {key}
    spent = [(key, now - timedelta(hours=2), RETRO_MISSING_MAX)]
    assert retro_due_keys([], {}, spent, now, missing=missing) == set()


def test_no_retro_is_owed_while_the_switch_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.scheduled import scheduler

    monkeypatch.setenv("MINIONS_INTELLIGENCE_COHORT", f"{T}:{P}")
    monkeypatch.setenv("MINIONS_INTELLIGENCE_REFRESH", "off")

    def no_db() -> Any:
        raise AssertionError("read the retro table while the switch is off")

    monkeypatch.setattr("minions.db.connection.connect", no_db)
    assert scheduler._retro_owed_keys([], START, {(T, "go-tally", "d")}) == set()
    monkeypatch.delenv("MINIONS_INTELLIGENCE_REFRESH")
    monkeypatch.delenv("MINIONS_INTELLIGENCE_COHORT")
    assert scheduler._retro_owed_keys([], START, {(T, "go-tally", "d")}) == set()


def _losing_claim(w: World) -> dict[str, bool]:
    lost = {"now": False}
    held = w.deps.claims.assert_holder
    w.deps.claims.assert_holder = (  # type: ignore[method-assign]
        lambda c: not lost["now"] and held(c)
    )
    return lost


def test_a_lost_claim_writes_nothing(tmp_path: Path) -> None:
    w = World(tmp_path)
    lost = _losing_claim(w)
    put = w.deps.receipts.put

    def put_then_lose(receipt: cp.StageReceipt) -> cp.StageReceipt:
        out = put(receipt)
        if receipt.stage == "lead":
            lost["now"] = True  # another visit takes the sprint after the lead
        return out

    w.deps.receipts.put = put_then_lose  # type: ignore[method-assign]
    d = decision()
    report = w.visit(d, AFTER)
    assert w.terminal(d) is not None
    assert report.retros == [f"{d.id}:claim_lost"]
    assert w.store.get(scope(d).retro_id) is None


def test_a_claim_lost_just_before_the_write_writes_nothing(tmp_path: Path) -> None:
    def lose() -> RetroInputs:
        lost["now"] = True
        return SIMPLE

    w = World(tmp_path, inputs=lose)
    lost = _losing_claim(w)
    d = decision()
    report = w.visit(d, AFTER)
    assert report.retros == [f"{d.id}:claim_lost"]
    assert w.store.get(scope(d).retro_id) is None


def test_a_failed_addendum_is_reported_and_stays_owed(tmp_path: Path) -> None:
    w = World(tmp_path)
    d = decision()
    w.visit(d, AFTER)

    def broken(_a: Any) -> Any:
        raise RuntimeError("addenda down")

    w.store.put_addendum = broken  # type: ignore[method-assign]
    w.answers.append(answer("r1", AFTER + timedelta(hours=2)))
    report = w.visit(d, AFTER + timedelta(hours=3), "grace")
    assert report.retros == [f"{d.id}:written+addendum_failed"]
    assert w.store.addenda_for(scope(d).retro_id) == []


def test_production_evidence_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    """The production hook: only this sprint's real orders count, and a
    rollback counts as reverted only when its own run merged by the cutoff
    in the same tenant and project."""
    from minions.deployments.revert import KIND as REVERT_KIND
    from minions.scheduled import sprint_close as sc

    monkeypatch.setenv("MINIONS_INTELLIGENCE_COHORT", f"{T}:{P}")
    d = pinned(decision(), pin())
    task_id = str(uuid4())
    revert = decision(9)
    revert.__pydantic_extra__ = {"kind": REVERT_KIND, "merge_sha": "m7"}

    class Store:
        def __init__(self, items: list[Any]) -> None:
            self.items = items

        def list_all(self) -> list[Any]:
            return self.items

        def get(self, rid: str) -> Any:
            return revert if rid == str(revert.id) else None

    def run(dec: Decision, **kw: Any) -> Any:
        r = _Run(dec, **kw)
        r.dry_run = kw.get("dry_run", False)
        return r

    runs = Store(
        [
            run(d, task_id=task_id, skipped=True, code="preflight_failed"),
            run(d, task_id="not-an-order", skipped=True, code="preflight_failed"),
            run(d, task_id=task_id, skipped=True, code="preflight_failed"),
        ]
    )
    runs.items[2].dry_run = True
    # The rollback has no run yet: a filed proposal.

    class Deploys:
        def list_for_project(self, _p: str) -> list[Any]:
            return [_Deploy("m7", 7, str(revert.id))]

    monkeypatch.setattr(
        "minions.deployments.store_factory.make_deployment_store", lambda _p: Deploys()
    )

    class Task:
        id = task_id

    hook = sc._close_retro(
        manifests_by_key={}, engineer_runs_store=runs, questions=[],
        tasks_for=lambda _d: [Task()], decision_store=Store([]),
    )  # fmt: skip
    assert hook is not None

    class Ctx:
        decision = d
        window = WINDOW

    got = hook.inputs_for(Ctx(), _Receipt([{"pr_number": 7, "merge_sha": "m7"}]), scope(d), {})
    assert [r.task_id for r in got.runs] == [task_id]
    assert got.sources["runs_not_this_sprint"] == "2"
    assert [(r.pr_number, r.state) for r in got.reverts] == [(7, "proposed")]
    assert not any(c.cause == "revert" for c in build_lessons(got))
    # Once something under it merged (here: a PR in another repository), the
    # reversal of m7 itself is still unproven: unverified, never "reverted",
    # and no reviewer lesson, wherever and whenever that run merged.
    revert.tenant_id = d.tenant_id
    rb = run(revert, task_id="x", pr_state="merged", merged_at=CUTOFF - timedelta(minutes=1))
    rb.pr_url = "https://github.com/other/unrelated/pull/12"
    runs.items.append(rb)
    merged = hook.inputs_for(Ctx(), _Receipt([{"pr_number": 7, "merge_sha": "m7"}]), scope(d), {})
    assert [r.state for r in merged.reverts] == ["unverified"]
    assert not any("reverted" in ln.text for ln in build_lines(merged))
    assert not any(c.cause == "revert" for c in build_lessons(merged))


def test_a_closed_sprint_with_an_owed_retro_gets_its_grace_visit() -> None:
    from minions.scheduled.scheduler import close_dues, retro_due_keys

    d = str(uuid4())
    now = START + timedelta(days=3)
    keys = retro_due_keys([(T, "go-tally", d, "pending", None)], {}, [], now)
    rows = [(T, "go-tally", d, START, START, START.isoformat(), WINDOW.end.isoformat())]
    dues = close_dues(
        rows, closed_sprints={(T, "go-tally", d)}, finished_keys=set(),
        cadence_by_project={}, sync_keys=keys,
    )  # fmt: skip
    assert [(x.decision_id, x.visit) for x in dues[(T, "go-tally")]] == [(d, "grace")]
    none = close_dues(
        rows, closed_sprints={(T, "go-tally", d)}, finished_keys=set(),
        cadence_by_project={}, sync_keys=set(),
    )  # fmt: skip
    assert none == {}


# ---- Postgres -----------------------------------------------------------------------

PG = os.environ.get("MINIONS_TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="needs MINIONS_TEST_DATABASE_URL")
def test_postgres_store_keeps_the_same_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg

    from minions.retro.model import Retro
    from minions.retro.store_postgres import PostgresRetroStore

    assert PG is not None
    sql = (
        Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0069_knowledge_retros.sql"
    ).read_text()
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(sql)
        conn.execute(sql)  # idempotent
    monkeypatch.setenv("MINIONS_DATABASE_URL", PG)
    store = PostgresRetroStore()
    d = decision()
    s = scope(d)
    for attempt in range(1, MAX_RETRIES + 1):
        assert store.fail(s, "term", "Boom", START).attempts == attempt
    written = Retro(
        id=s.retro_id, tenant_id=T, project_id=P, project=d.project, generation=1,
        decision_id=str(d.id), window_start=WINDOW.start, terminal_receipt_id="term",
        status="written", lines=[], created_at=START, written_at=START,
    )  # fmt: skip
    got = store.write(written)
    assert got.status == "written" and got.attempts == MAX_RETRIES
    assert store.write(written.model_copy(update={"drift": {"state": "x"}})) == got
    assert store.fail(s, "term", "Boom", START) == got
    a = Addendum(
        id=addendum_id(s.retro_id, "correction", "r", "1"), retro_id=s.retro_id, tenant_id=T,
        project_id=P, source_kind="correction", source_ref="r", source_revision="1",
        created_at=START,
    )  # fmt: skip
    assert store.put_addendum(a) is not None and store.put_addendum(a) is None
    assert [x.id for x in store.addenda_for(s.retro_id)] == [a.id]
    s2 = scope(decision(2))
    for _ in range(MAX_RETRIES + 1):
        last = store.fail(s2, "term", "Boom", START)
    assert last.status == "unverified"
    assert (
        store.write(written.model_copy(update={"id": s2.retro_id, "decision_id": s2.decision_id}))
        == last
    )


def test_an_answer_with_no_thumbs_for_this_sprint_is_applied_once_with_no_line(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    d = decision()
    w.visit(d, AFTER)
    empty = OwnerAnswer(
        receipt_id="question:q9", revision="r9", thumbs={}, answered_at=AFTER + timedelta(hours=1)
    )
    w.answers.append(empty)
    assert w.visit(d, AFTER + timedelta(hours=2), "grace").retros == [f"{d.id}:written+1"]
    assert w.visit(d, AFTER + timedelta(hours=3), "grace").retros == [f"{d.id}:written"]
    addenda = w.store.addenda_for(scope(d).retro_id)
    assert [(a.source_revision, a.lines) for a in addenda] == [("r9", [])]
