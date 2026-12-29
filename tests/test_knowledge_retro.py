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
from minions.retro.live import drift_for_plan, inputs_from, owner_answer_from, scope_for_manifest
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

        def inputs_for(_ctx: Any, _r: Any, _s: RetroScope) -> RetroInputs:
            self.inputs_calls += 1
            if callable(self._inputs):
                return self._inputs()  # type: ignore[no-any-return]
            return SIMPLE

        self.hook = CloseRetro(
            store=self.store,
            scope_for=scope_for,
            inputs_for=inputs_for,
            drift_for=lambda _d, _s: {"state": "not_pinned"},
            owner_answer_for=lambda _d: self.answers[-1],
        )
        self.deps = cp.CloseDeps(
            receipts=cp.InMemoryReceiptStore(),
            claims=cp.InMemoryClaimStore(),
            terminal=cp.InMemoryTerminalStore(),
            stages=stages(),
            terminal_receipt_for=floor_receipt_for,
            retro=self.hook,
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
        def at_close(self, *_a: Any) -> str:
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


def test_scope_is_canonical_and_cohort_gated() -> None:
    d = decision()
    resolve = lambda _m: (_Canonical(_Ref(T, P, 2)), "")  # noqa: E731
    s, why = scope_for_manifest(object(), d, WINDOW, resolve=resolve, enabled=lambda *_: (True, ""))
    assert s is not None and (s.project_id, s.generation) == (P, 2) and why == ""
    off, why = scope_for_manifest(
        object(), d, WINDOW, resolve=resolve, enabled=lambda *_: (False, "off")
    )
    assert off is None and why == "not_enabled"
    other = lambda _m: (_Canonical(_Ref(T2, P)), "")  # noqa: E731
    assert (
        scope_for_manifest(object(), d, WINDOW, resolve=other, enabled=lambda *_: (True, ""))[0]
        is None
    )
    assert scope_for_manifest(None, d, WINDOW)[0] is None
    founder = decision(tenant="")
    founder.tenant_id = None
    assert scope_for_manifest(object(), founder, WINDOW, resolve=resolve)[0] is None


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
    resolve = lambda _m: (_Canonical(_Ref(T, P)), "")  # noqa: E731
    assert scope_for_manifest(object(), decision(), WINDOW, resolve=resolve)[0] is None
    monkeypatch.setenv("MINIONS_INTELLIGENCE_REFRESH", "on")
    assert scope_for_manifest(object(), decision(), WINDOW, resolve=resolve)[0] is not None


class _Run:
    def __init__(self, d: Decision, **kw: Any) -> None:
        self.decision_id = str(d.id)
        self.tenant_id = d.tenant_id
        self.task_id = kw.pop("task_id", "t1")
        self.skipped = kw.pop("skipped", False)
        self.skip_reason_code = kw.pop("code", None)
        self.pr_state = kw.pop("pr_state", None)
        for k, v in kw.items():
            setattr(self, k, v)


class _Receipt:
    def __init__(self, prs: list[dict[str, Any]]) -> None:
        self.id = "term-1"
        self.prs = prs


class _Deploy:
    def __init__(self, merge_sha: str, pr: int, revert: str | None) -> None:
        self.id = uuid4()
        self.merge_sha, self.pr_number, self.revert_decision_id = merge_sha, pr, revert


def test_inputs_take_only_this_tenants_runs_and_join_reverts_by_merge_sha() -> None:
    d = decision()
    other = decision(tenant=T2)
    runs = [
        _Run(d, task_id="a", skipped=True, code="preflight_failed"),
        _Run(d, task_id="b", pr_state="merged"),
        _Run(other, task_id="c", skipped=True, code="x"),
    ]
    # A run with this decision id but another tenant does not count.
    runs[2].decision_id = str(d.id)
    with_sha = inputs_from(
        decision=d,
        receipt=_Receipt([{"pr_number": 7, "merge_sha": "m7"}]),
        runs=runs,
        stage_ids={"floor": ["stage:floor:1"]},
        deployments=[_Deploy("m7", 7, "rev"), _Deploy("m8", 7, "rev"), _Deploy("m7", 7, None)],
    )
    assert [r.task_id for r in with_sha.runs] == ["a", "b"]
    assert [p.receipt_id for p in with_sha.preflight] == [f"run:{d.id}:a"]
    assert with_sha.sources["reverts"] == "read" and len(with_sha.reverts) == 1
    no_sha = inputs_from(
        decision=d,
        receipt=_Receipt([{"pr_number": 7, "merge_sha": None}]),
        runs=runs,
        stage_ids={},
        deployments=[_Deploy("m7", 7, "rev")],
    )
    assert no_sha.sources["reverts"] == "unverified" and no_sha.reverts == []
    unreadable = inputs_from(
        decision=d, receipt=_Receipt([{"pr_number": 7, "merge_sha": "m7"}]), runs=runs,
        stage_ids={}, deployments=None,
    )  # fmt: skip
    assert unreadable.sources["reverts"] == "unverified"


class _Current:
    def __init__(self, baseline: str, version: int) -> None:
        self.baseline_id, self.version = baseline, version


def test_drift_compares_the_pinned_version_with_the_current_one() -> None:
    s = scope(decision())
    pin = {
        "enabled": True, "tenant_id": T, "project_id": P, "generation": 1,
        "baseline_id": "b1", "version": 1,
    }  # fmt: skip
    assert drift_for_plan(None, s, None) == {"state": "not_pinned"}
    assert drift_for_plan({"enabled": False}, s, None)["state"] == "not_pinned"
    assert drift_for_plan(pin, s, _Current("b1", 1))["state"] == "none"
    assert drift_for_plan(pin, s, _Current("b2", 2))["state"] == "drifted"
    assert drift_for_plan(pin, s, None)["state"] == "unknown"
    assert drift_for_plan(pin, s, RuntimeError("down"))["state"] == "unknown"
    assert drift_for_plan({**pin, "generation": 2}, s, _Current("b2", 2))["state"] == (
        "generation_changed"
    )
    assert drift_for_plan({**pin, "project_id": P2}, s, _Current("b1", 1))["state"] == (
        "other_scope"
    )


class _Q:
    def __init__(self, d: Decision, at: datetime, thumbs: dict[str, str]) -> None:
        self.id = uuid4()
        self.related_decision_id = d.id
        self.answered_at = at
        self.kind = "sprint_review"
        self.status = "answered"
        self.model_extra = {"parsed_answer": {"thumbs": thumbs}}
        self.approval_revision = None
        self.filed_snapshot = None


def test_owner_answer_revision_changes_with_the_answer() -> None:
    d = decision()
    q = _Q(d, START, {"a": "up"})
    first = owner_answer_from([q], d)
    assert first is not None and first.thumbs == {"a": "up"}
    assert owner_answer_from([q], d) == first
    q.model_extra = {"parsed_answer": {"thumbs": {"a": "down"}}}
    second = owner_answer_from([q], d)
    assert second is not None and second.revision != first.revision
    assert owner_answer_from([q], decision(2)) is None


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
