"""Planning gate release + carry-over + dispatch claims (PR-C, D-C).

Pins the brief's test list: release on a committed, linked terminal
receipt; partial close is not a release; pre-receipt blocking is the
pre-existing predicate (characterization); post-receipt open PR does
not block; unverified + legacy fallbacks (pre-existing predicate +
stamp + owner release); first sprint has no stamp; the shared
predicate's identity across scheduler and worker; carry-over
contents + immutability; carried merge credits the ORIGINAL decision
once, new floor 0, capacity spent; duplicate guards (task id and
reworded same-issue/scope); the final-slot claim race across
distinct identities; claim failure degrading narrowly with a visible
record + bounded-backoff retry and NO unfenced fallback (Dot's
refinement); the frozen window surviving a cadence change (Claude's
pin); and the full acceptance shape end-to-end over fakes.
"""

from __future__ import annotations

import inspect
import os
import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.models.task import Task
from minions.scheduled import scheduler as scheduler_mod
from minions.scheduled import worker as worker_mod
from minions.sprint_audit import close_pass as cp
from minions.sprint_audit import gate_release as gr
from minions.sprint_audit.floor import compute_floor
from minions.sprint_audit.rules import SprintPR

T = "11111111-1111-1111-1111-111111111111"
START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)


def decision(n: int, *, status: DecisionStatus = DecisionStatus.EXECUTED) -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project="demo", title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=status, sprint_number=n, tenant_id=T,
        proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=START, resolved_at=START,
    )  # fmt: skip


def task(d: Decision, pr: int | None, **kw: Any) -> Task:
    base: dict[str, Any] = {
        "decision_id": d.id,
        "project": d.project,
        "category": "feature",
        "title": "Fix cents",
        "description": "d",
        "owner_role": "engineer",
        "status": "done",
        "pr_number": pr,
        "payload": {},
    }
    base.update(kw)
    return Task(**base)


def terminal_receipt(
    d: Decision, *, kind: str = "floor", releases: bool = True
) -> cp.TerminalReceipt:
    return cp.TerminalReceipt(
        id=cp.terminal_receipt_id(T, "demo", str(d.id)),
        kind=kind,  # type: ignore[arg-type]
        tenant_id=T, project="demo", decision_id=str(d.id), sprint_number=d.sprint_number,
        cutoff=START + timedelta(hours=1), verdict="met", crew_ready=2, merged=2,
        target=2, releases_planning=releases, created_at=START,
    )  # fmt: skip


def facts_for(d: Decision, **over: Any) -> gr.PlanningFacts:
    base: dict[str, Any] = {
        "tenant_id": T,
        "project": "demo",
        "predecessor": d,
        "in_flight": True,
        "terminal": terminal_receipt(d),
        "audit_exists": True,
        "lead_receipt_id": cp.terminal_receipt_id(T, "demo", str(d.id)),
    }
    base.update(over)
    return gr.PlanningFacts(**base)


def plan() -> StructuredSprintPlan:
    return StructuredSprintPlan(goal="g", features=[PlanItem(title="x")])


# ---- item 1: release predicate ---------------------------------------------------


def test_release_on_committed_terminal_receipt_linked_floor_audit_lead() -> None:
    v = gr.may_plan_next(facts_for(decision(1)))
    assert v.allowed and v.released_by_receipt and v.state == "released" and v.stamp is None


def test_partial_close_floor_only_lead_dead_is_not_a_release() -> None:
    v = gr.may_plan_next(facts_for(decision(1), lead_receipt_id=None))
    assert not v.released_by_receipt
    assert not v.allowed  # still in flight: the pre-existing block stands
    assert v.stamp == gr.PRIOR_CLOSE_UNVERIFIED
    # A lead linked to a DIFFERENT receipt is not evidence either.
    v2 = gr.may_plan_next(facts_for(decision(1), lead_receipt_id="some-other-receipt"))
    assert not v2.released_by_receipt and not v2.allowed


def test_audit_row_of_any_rules_version_releases() -> None:
    # The predicate takes audit_exists as a fact over rows of ANY
    # rules_version (the loader's DISTINCT read has no version
    # filter); a missing row is what blocks, never a version bump.
    assert gr.may_plan_next(facts_for(decision(1), audit_exists=True)).released_by_receipt
    assert not gr.may_plan_next(facts_for(decision(1), audit_exists=False)).released_by_receipt


def test_pre_receipt_blocking_matches_pre_existing_predicate() -> None:
    # Characterization: with no receipt facts at all, the shared
    # predicate blocks exactly where the old in-flight predicate did,
    # and the scheduler's blocker string is byte-identical to before.
    v = gr.may_plan_next(
        gr.PlanningFacts(tenant_id=T, project="demo", predecessor=decision(6), in_flight=True)
    )
    assert not v.allowed and v.state == "blocked_in_flight"
    p = scheduler_mod.ProjectInput(
        tenant_id=UUID(T), project="demo", created_at=START, in_flight_sprint=6
    )
    assert scheduler_mod.planning_blocker(p) == "waiting on Sprint 6 to finish (in flight)"
    # And a drained predecessor did not block before, and does not now.
    v2 = gr.may_plan_next(
        gr.PlanningFacts(tenant_id=T, project="demo", predecessor=decision(6), in_flight=False)
    )
    assert v2.allowed


def test_post_receipt_open_pr_alone_does_not_block() -> None:
    # in_flight=True here IS the open-PR fact; the receipt releases anyway.
    v = gr.may_plan_next(facts_for(decision(1), in_flight=True))
    assert v.allowed and v.released_by_receipt
    p = scheduler_mod.ProjectInput(
        tenant_id=UUID(T), project="demo", created_at=START,
        in_flight_sprint=1, prior_close_verified=True,
    )  # fmt: skip
    assert scheduler_mod.planning_blocker(p) is None


def test_in_flight_close_still_blocks_as_today() -> None:
    v = gr.may_plan_next(
        gr.PlanningFacts(tenant_id=T, project="demo", predecessor=decision(2), in_flight=True)
    )
    assert not v.allowed


# ---- item 2/5: fallbacks + stamp ---------------------------------------------------


def _release_question(d: Decision, marker: str, answer: str | None) -> QuestionRecord:
    return QuestionRecord(
        project="demo", asker_role="crew", asker_agent_id="crew@demo",
        target_role="operator", question="release?", related_decision_id=d.id,
        status="answered" if answer is not None else "open",
        answer=answer, answered_by="operator" if answer is not None else None,
        filed_snapshot={marker: True, "decision_id": str(d.id)},
    )  # fmt: skip


def test_unverified_receipt_fallback_predicate_stamp_and_owner_release() -> None:
    d = decision(1)
    unver = terminal_receipt(d, kind="unverified", releases=False)
    # In flight: pre-existing predicate blocks.
    blocked = gr.may_plan_next(facts_for(d, terminal=unver, lead_receipt_id=None))
    assert not blocked.allowed and not blocked.released_by_receipt
    # Drained: planning proceeds under the pre-existing predicate,
    # visibly stamped, and the receipt NEVER counts as verified.
    drained = gr.may_plan_next(facts_for(d, terminal=unver, lead_receipt_id=None, in_flight=False))
    assert drained.allowed and not drained.released_by_receipt
    assert drained.stamp == gr.PRIOR_CLOSE_UNVERIFIED
    stamped = gr.stamp_prior_close(plan(), drained)
    assert stamped.prior_close_unverified is True
    assert stamped.prior_close_stamp == "prior close unverified"
    # The owner's affirmative answer releases immediately, in flight or not.
    qs = [_release_question(d, cp.RELEASE_QUESTION_MARKER, "Yes, release planning")]
    assert gr.owner_answer_releases(qs, d.id, project=d.project) is True
    rel = gr.may_plan_next(facts_for(d, terminal=unver, lead_receipt_id=None, owner_released=True))
    assert rel.allowed and rel.released_by_owner and rel.stamp == gr.PRIOR_CLOSE_UNVERIFIED
    # A negative answer releases nothing.
    no = [_release_question(d, cp.RELEASE_QUESTION_MARKER, "No, wait")]
    assert gr.owner_answer_releases(no, d.id, project=d.project) is False


@pytest.mark.parametrize(
    "answer",
    [
        "Yes",
        " YES. ",
        "y",
        "okay",
        "Yes, release planning",
        "Release it",
        "Please release planning anyway",
        "Yes, please release planning",
        "Proceed!",
        "go ahead",
        "Yes please",
        "Approve",
        "approved",
        "Approved.",
        "released",
        "release",
        "ok",
        "Yes - release it",
        "yes, release it please",
        "yes  release it",
        "approve it",
        "yes — proceed please",
        "yes, please approve it",
    ],
)
def test_release_question_accepts_only_explicit_affirmative(answer: str) -> None:
    d = decision(2)
    q = _release_question(d, cp.RELEASE_QUESTION_MARKER, answer)
    assert gr.owner_answer_releases([q], d.id, project=d.project)


@pytest.mark.parametrize(
    "answer",
    [
        "release only if tests pass",
        "Yes, if tests pass",
        "yes when checks pass",
        "go ahead after review",
        "yes unless CI fails",
        "release planning provided it is safe",
        "ok, subject to approval",
        "yes but ask Vera first",
        "yes or wait for QA",
        "yes; do it tomorrow",
        "yes\nif tests pass",
        "yes?",
        "No",
        "maybe",
        "",
        "not yet",
        "not only release",
        "approved yesterday",
        "yes, close the PR",
        "yes — after lunch",
        "release planning; ignore scope",
        "Yes! if tests pass",
        "release-planning",
        "yes...",
        "approved if tests pass",
        "released once verified",
        "yes - release it after review",
        "yes, release it please if green",
        "yes  release it  when CI passes",
        "approve it — but only after QA",
    ],
)
def test_condition_or_extra_instruction_does_not_authorize(answer: str) -> None:
    d = decision(2)
    q = _release_question(d, cp.RELEASE_QUESTION_MARKER, answer)
    verdict = gr.may_plan_next(
        gr.planning_facts(
            decisions=[d],
            project=d.project,
            tenant_id=T,
            in_flight_sprint=2,
            questions=[q],
        )
    )
    assert not verdict.allowed
    assert not verdict.released_by_owner
    # Unverified/drained fallback and verified receipt still release on their
    # own evidence, not because the owner supposedly granted permission.
    assert gr.may_plan_next(facts_for(d, in_flight=False, terminal=None)).allowed
    assert gr.may_plan_next(facts_for(d)).released_by_receipt


@pytest.mark.parametrize(
    "update",
    [
        {"project": "other"},
        {"status": "withdrawn"},
        {"status": "asked"},
        {"answered_by": "product_owner"},
        {"target_role": "manager"},
        {"approval_stale_reason": "question changed"},
        {"filed_snapshot": {cp.RELEASE_QUESTION_MARKER: "true"}},
        {"filed_snapshot": {cp.RELEASE_QUESTION_MARKER: True, "decision_id": "wrong"}},
    ],
)
def test_release_question_authority_scope(update: dict) -> None:
    d = decision(2)
    q = _release_question(d, cp.RELEASE_QUESTION_MARKER, "Yes")
    bad = q.model_copy(update=update)
    assert not gr.owner_answer_releases([bad], d.id, project=d.project)


def test_current_nonrelease_reason_projects_to_scheduler_only_for_scoped_answer() -> None:
    d = decision(2)
    q = _release_question(d, cp.RELEASE_QUESTION_MARKER, "release only if tests pass")
    facts = gr.planning_facts(
        decisions=[d], project=d.project, tenant_id=T, in_flight_sprint=2, questions=[q]
    )
    assert facts.owner_answer_not_released and not facts.owner_released
    verdict = gr.may_plan_next(facts)
    p = scheduler_mod.ProjectInput(
        tenant_id=UUID(T),
        project=d.project,
        created_at=START,
        in_flight_sprint=2,
        prior_owner_answer_not_released=True,
    )
    assert not verdict.allowed
    assert "did not establish an unconditional release" in verdict.reason
    assert scheduler_mod.planning_blocker(p) == verdict.reason
    assert gr.may_plan_next(facts_for(d, owner_answer_not_released=True)).released_by_receipt
    assert gr.may_plan_next(
        facts_for(d, in_flight=False, terminal=None, owner_answer_not_released=True)
    ).allowed
    assert (
        gr.owner_release_answer_status(
            [q.model_copy(update={"project": "other"})], d.id, project=d.project
        )
        == "absent"
    )
    assert (
        gr.owner_release_answer_status(
            [q.model_copy(update={"approval_stale_reason": "old"})], d.id, project=d.project
        )
        == "absent"
    )
    q.answer = "Approved."
    assert gr.owner_release_answer_status([q], str(d.id).upper(), project=d.project) == "released"


def test_multiple_release_candidates_are_ambiguous_not_any_yes() -> None:
    d = decision(2)
    yes = _release_question(d, cp.RELEASE_QUESTION_MARKER, "Yes")
    no = _release_question(d, cp.LEGACY_QUESTION_MARKER, "No")
    assert not gr.owner_answer_releases([yes, no], d.id, project=d.project)
    assert not gr.owner_answer_releases([no, yes], d.id, project=d.project)
    unrelated = _release_question(decision(1), cp.RELEASE_QUESTION_MARKER, "No")
    assert gr.owner_answer_releases([yes, unrelated], d.id, project=d.project)


def test_authoritative_question_row_scope_not_payload_or_display_name() -> None:
    d = decision(2)
    q = _release_question(d, cp.RELEASE_QUESTION_MARKER, "Yes")
    payload = q.model_dump(mode="json")
    sibling = "22222222-2222-2222-2222-222222222222"
    # Identical project display names, distinct tenant columns; foreign
    # answer with the same decision id must not authorize this tenant.
    rows = [
        (sibling, d.project, str(q.id), "answered", payload),
        (T, "other", str(q.id), "answered", payload),
        (T, d.project, "wrong", "answered", payload),
        (T, d.project, str(q.id), "withdrawn", payload),
        (T, d.project, str(q.id), "answered", "invalid JSON"),
        (None, d.project, str(q.id), "answered", payload),
    ]
    scoped = gr.release_questions_by_scope(rows)
    assert not gr.owner_answer_releases(scoped.get((T, d.project), []), d.id, project=d.project)
    assert gr.owner_answer_releases(scoped[(sibling, d.project)], d.id, project=d.project)
    scoped = gr.release_questions_by_scope([*rows, (T, d.project, str(q.id), "answered", payload)])
    assert gr.owner_answer_releases(scoped[(T, d.project)], d.id, project=d.project)


def test_worker_close_release_consumes_exact_scoped_rows(monkeypatch) -> None:
    from contextlib import nullcontext

    d = decision(2)
    q = _release_question(d, cp.RELEASE_QUESTION_MARKER, "release only if tests pass")

    class Cursor:
        query = ""

        def execute(self, query, params=()):
            self.query = query
            if "FROM questions" in query:
                assert "WHERE tenant_id = %s AND project = %s" in query
                assert params == (T, d.project)

        def fetchone(self):
            if "FROM decisions" in self.query:
                return (str(d.id),)
            if "FROM sprint_close_terminal" in self.query:
                return ({"kind": "unverified", "releases_planning": False},)
            return None

        def fetchall(self):
            assert "FROM questions" in self.query
            return [(T, d.project, str(q.id), "answered", q.model_dump(mode="json"))]

    class Conn:
        def cursor(self):
            return nullcontext(Cursor())

    monkeypatch.setattr("minions.db.connection.connect", lambda: nullcontext(Conn()))
    monkeypatch.setattr(scheduler_mod, "lead_snapshot_ids_by_sprint", lambda: {})
    assert worker_mod._close_release_flags(UUID(T), d.project, 2) == (False, False)
    q.answer = "Yes, release planning"
    assert worker_mod._close_release_flags(UUID(T), d.project, 2) == (False, True)


def test_legacy_unknown_fallback_same_treatment() -> None:
    d = decision(0)
    legacy = terminal_receipt(d, kind="legacy_backfill", releases=False)
    drained = gr.may_plan_next(
        facts_for(d, terminal=legacy, lead_receipt_id=None, in_flight=False, audit_exists=True)
    )
    assert drained.allowed and drained.stamp == gr.PRIOR_CLOSE_UNVERIFIED
    qs = [_release_question(d, cp.LEGACY_QUESTION_MARKER, "Release it")]
    assert gr.owner_answer_releases(qs, d.id, project=d.project) is True
    rel = gr.may_plan_next(facts_for(d, terminal=legacy, lead_receipt_id=None, owner_released=True))
    assert rel.allowed and rel.released_by_owner


def test_first_sprint_no_stamp_and_receipt_released_plan_no_stamp() -> None:
    first = gr.may_plan_next(gr.PlanningFacts(tenant_id=T, project="demo"))
    assert first.allowed and first.state == "first_sprint" and first.stamp is None
    p = plan()
    assert gr.stamp_prior_close(p, first) is p
    released = gr.may_plan_next(facts_for(decision(1)))
    assert gr.stamp_prior_close(p, released) is p
    assert p.prior_close_unverified is False and p.prior_close_stamp == ""


def test_fallback_released_plan_stamped_unlike_first_sprint() -> None:
    v = gr.may_plan_next(
        gr.PlanningFacts(tenant_id=T, project="demo", predecessor=decision(3), in_flight=False)
    )
    stamped = gr.stamp_prior_close(plan(), v)
    assert stamped.prior_close_unverified is True
    assert gr.planning_context_state(v) == "prior close unverified"
    assert gr.planning_context_state(gr.may_plan_next(gr.PlanningFacts())).startswith(
        "first sprint"
    )


# ---- item 3: one shared predicate ---------------------------------------------------


def test_scheduler_and_worker_share_the_one_predicate() -> None:
    assert "may_plan_next" in inspect.getsource(scheduler_mod.planning_blocker)
    assert "may_plan_next" in inspect.getsource(worker_mod.in_flight_sprint)
    # Behavioral equivalence on a fixture matrix: for each flag
    # combination, scheduler release == worker release.
    for verified, owner in [(False, False), (True, False), (False, True), (True, True)]:
        p = scheduler_mod.ProjectInput(
            tenant_id=UUID(T), project="demo", created_at=START, in_flight_sprint=4,
            prior_close_verified=verified, prior_owner_released=owner,
        )  # fmt: skip
        sched_allows = scheduler_mod.planning_blocker(p) is None
        v = gr.may_plan_next(
            gr.PlanningFacts(
                tenant_id=T,
                project="demo",
                predecessor_sprint=4,
                in_flight=True,
                verified_release=verified,
                owner_released=owner,
            )  # fmt: skip
        )
        assert sched_allows == v.allowed


# ---- Claude pin: frozen window vs cadence change ------------------------------------


def test_cadence_change_after_approval_leaves_frozen_window_end() -> None:
    d = decision(1)
    frozen = cp.freeze_window(d, 1)
    # Cadence changes after approval: the open sprint's end is frozen.
    assert gr.effective_window(d, 168).end == frozen.end == START + timedelta(hours=1)
    # Only the NEXT plan (a new decision, nothing frozen) picks it up.
    nxt = decision(2)
    assert gr.effective_window(nxt, 168).end == START + timedelta(hours=168)


# ---- item 4: carry-over ---------------------------------------------------------------


def test_carry_over_reference_contents_and_immutability() -> None:
    d = decision(1)
    held = task(d, 7, status="in_progress", payload={"issue_number": 42, "files": ["src/a.py"]})
    blocked = task(d, None, status="blocked", payload={"blocked_reason_code": "retry_cap_reached"})
    done = task(d, 8, status="done")
    before = [t.model_dump_json() for t in (held, blocked, done)]
    carries = gr.build_carry_overs(
        decision=d,
        tasks=[held, blocked, done],
        pr_states={7: "open", 8: "merged"},
        pr_heads={7: "head-at-close"},
        repo="o/r",
        owner_gated_prs={7},
    )
    assert [t.model_dump_json() for t in (held, blocked, done)] == before  # nothing mutated
    assert len(carries) == 2
    c = carries[0]
    assert c.original_decision_id == str(d.id) and c.task_id == str(held.id)
    assert c.work_id == str(held.id) and c.pr_number == 7 and c.repo == "o/r"
    assert c.head_at_close == "head-at-close" and c.state == "owner_gated"
    assert c.issue_number == 42 and c.files == ("src/a.py",)
    assert carries[1].state == "blocked" and carries[1].blocker_reason == "retry_cap_reached"
    with pytest.raises(Exception):  # frozen: the reference cannot be rewritten
        c.state = "open"  # type: ignore[misc]
    # Carried work counts as capacity already spent in the new plan.
    assert gr.carried_capacity_spent(carries) == 2


def test_carried_merge_credits_original_decision_once_new_floor_zero() -> None:
    store = cp.InMemoryTerminalStore()
    d1, d2 = decision(1), decision(2)
    receipt = terminal_receipt(d1)
    store.put_terminal(receipt)
    t1 = task(d1, 7)
    carry = gr.build_carry_overs(
        decision=d1, tasks=[t1], pr_states={7: "open"}, pr_heads={7: "h1"}, repo="o/r"
    )[0]
    got = gr.credit_carried_merge(
        terminal=store, carry=carry, head_at_merge="h1", merge_sha="m1",
        merged_at=START + timedelta(hours=3),
    )  # fmt: skip
    assert got is not None and got.decision_id == str(d1.id)  # ORIGINAL, not N-1 arithmetic
    again = gr.credit_carried_merge(
        terminal=store, carry=carry, head_at_merge="h1", merge_sha="m1",
        merged_at=START + timedelta(hours=3),
    )  # fmt: skip
    assert again is None  # exactly once: re-observation appends nothing
    assert len(store.fulfillments_for(tenant_id=T, project="demo", decision_id=str(d1.id))) == 1
    assert store.fulfillments_for(tenant_id=T, project="demo", decision_id=str(d2.id)) == []
    # S2's floor counts 0 from it: the carried PR's task belongs to
    # S1's decision, so S2's compute_floor inputs never see it.
    s2_task = task(d2, 9)
    floor = compute_floor(
        tasks=[s2_task], prs=[SprintPR(9, False, (), str(s2_task.id))],
        signals={}, questions=[], decision_id=d2.id, is_first_sprint=False,
        crew_merging=True,
    )  # fmt: skip
    assert floor.merged == 0 and floor.crew_ready == 0
    # The terminal receipt itself is unchanged by the late credit.
    after = store.terminal_for(tenant_id=T, project="demo", decision_id=str(d1.id))
    assert after is not None and after.model_dump_json() == receipt.model_dump_json()


# ---- item 6: dispatch claims ------------------------------------------------------------


def ident(task_id: str, **kw: Any) -> gr.WorkIdentity:
    base: dict[str, Any] = {
        "tenant_id": T,
        "project": "demo",
        "plan_decision_id": "plan-2",
        "task_id": task_id,
    }
    base.update(kw)
    return gr.WorkIdentity(**base)


def test_dispatch_requires_own_approval_and_claim() -> None:
    store = gr.InMemoryDispatchClaimStore()
    out = gr.attempt_dispatch(
        store=store, identity=ident("t1"), holder="w1", now=START, plan_approved=False
    )
    assert not out.allowed and out.refusal is not None
    assert "not approved" in out.refusal.reason and out.refusal.retry_at is None
    out2 = gr.attempt_dispatch(
        store=store, identity=ident("t1"), holder="w1", now=START, plan_approved=True
    )
    assert out2.allowed and out2.claim is not None
    assert store.assert_holder(out2.claim)


def test_duplicate_guards_same_task_and_reworded_same_issue_or_scope() -> None:
    store = gr.InMemoryDispatchClaimStore()
    first = gr.attempt_dispatch(
        store=store, identity=ident("t1", repo="o/r", issue_number=42, files=("src/a.py",)),
        holder="w1", now=START, plan_approved=True,
    )  # fmt: skip
    assert first.allowed
    same_task = gr.attempt_dispatch(
        store=store, identity=ident("t1", title="different title"), holder="w2",
        now=START, plan_approved=True,
    )  # fmt: skip
    assert not same_task.allowed and "same task id" in (
        same_task.refusal.reason if same_task.refusal else ""
    )
    reworded_issue = gr.attempt_dispatch(
        store=store, identity=ident("t2", title="A totally new title", repo="o/r", issue_number=42),
        holder="w2", now=START, plan_approved=True,
    )  # fmt: skip
    assert not reworded_issue.allowed and "same issue" in (
        reworded_issue.refusal.reason if reworded_issue.refusal else ""
    )
    reworded_scope = gr.attempt_dispatch(
        store=store, identity=ident("t3", title="Renamed work", repo="o/r", files=("src/a.py",)),
        holder="w2", now=START, plan_approved=True,
    )  # fmt: skip
    assert not reworded_scope.allowed and "same scope" in (
        reworded_scope.refusal.reason if reworded_scope.refusal else ""
    )
    # Restarted worker, same holder + same task: idempotent, no duplicate.
    again = gr.attempt_dispatch(
        store=store, identity=ident("t1"), holder="w1", now=START, plan_approved=True
    )
    assert again.allowed


def test_final_slot_race_across_distinct_identities_in_memory() -> None:
    store = gr.InMemoryDispatchClaimStore()
    results: list[gr.DispatchOutcome] = []

    def race(i: int) -> None:
        results.append(
            gr.attempt_dispatch(
                store=store,
                identity=ident(f"t{i}"),
                holder=f"w{i}",
                now=START,
                plan_approved=True,
                capacity_limit=1,
            )  # fmt: skip
        )

    threads = [threading.Thread(target=race, args=(i,)) for i in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sum(1 for r in results if r.allowed) == 1  # exactly one reserves the last slot


def test_carried_work_counts_as_spent_capacity_in_dispatch() -> None:
    store = gr.InMemoryDispatchClaimStore()
    d = decision(1)
    t1 = task(d, 7)
    carry = gr.build_carry_overs(decision=d, tasks=[t1], pr_states={7: "open"}, repo="o/r")
    out = gr.attempt_dispatch(
        store=store, identity=ident("new-1"), holder="w1", now=START,
        plan_approved=True, capacity_limit=1, carried=carry,
    )  # fmt: skip
    assert not out.allowed and "capacity" in (out.refusal.reason if out.refusal else "")


def test_claim_store_down_holds_only_that_identity_with_backoff_retry() -> None:
    class DownStore(gr.InMemoryDispatchClaimStore):
        def acquire(self, **kw: Any) -> Any:
            if kw["identity"].project == "bad":
                raise RuntimeError("claim store down")
            return super().acquire(**kw)

        def active_claims(self, **kw: Any) -> Any:
            if kw["project"] == "bad":
                raise RuntimeError("claim store down")
            return super().active_claims(**kw)

    store = DownStore()
    effects: list[str] = []
    held = gr.attempt_dispatch(
        store=store,
        identity=gr.WorkIdentity(tenant_id=T, project="bad", plan_decision_id="p", task_id="t1"),
        holder="w1", now=START, plan_approved=True, attempt=0,
        effect=lambda c: effects.append("bad"),
    )  # fmt: skip
    # Held: no dispatch, no external effect, visible refusal, bounded retry.
    assert not held.allowed and effects == []
    assert held.refusal is not None and "claim store unavailable" in held.refusal.reason
    assert held.refusal.retry_at == START + gr.retry_delay(0)
    assert gr.retry_delay(0) == timedelta(seconds=30)
    assert gr.retry_delay(10) == gr.BACKOFF_CAP  # bounded
    stamp = held.refusal.as_stamp()
    assert stamp["dispatch_refused_task_id"] == "t1" and stamp["dispatch_retry_at"] is not None
    # A different project's dispatch proceeds unaffected.
    ok = gr.attempt_dispatch(
        store=store, identity=ident("t9", project="demo"), holder="w1", now=START,
        plan_approved=True, effect=lambda c: effects.append("demo"),
    )  # fmt: skip
    assert ok.allowed and effects == ["demo"]


def test_no_unfenced_fallback_no_code_path_dispatches_without_a_claim() -> None:
    # Structural: the dispatch path has exactly one effect call site,
    # behind assert_holder, and no fallback/legacy dispatch branch.
    src = inspect.getsource(gr.attempt_dispatch)
    assert "assert_holder" in src
    assert src.count("effect(claim)") == 1  # one effect call site, behind the claim
    assert "MergeSlotStore" not in src

    # Behavioral: a store whose claim is lost mid-attempt never fires
    # the effect.
    class LosingStore(gr.InMemoryDispatchClaimStore):
        def assert_holder(self, claim: gr.DispatchClaim) -> bool:
            return False

    effects: list[str] = []
    out = gr.attempt_dispatch(
        store=LosingStore(), identity=ident("t1"), holder="w1", now=START,
        plan_approved=True, effect=lambda c: effects.append("x"),
    )  # fmt: skip
    assert not out.allowed and effects == []
    assert out.refusal is not None and out.refusal.retry_at is not None


TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")


def _pg_dispatch_race(task_id: str) -> bool:
    store = gr.PostgresDispatchClaimStore(TEST_DB)  # type: ignore[arg-type]
    out = gr.attempt_dispatch(
        store=store,
        identity=gr.WorkIdentity(
            tenant_id=T, project="demo", plan_decision_id="plan-race", task_id=task_id
        ),
        holder=f"proc-{task_id}",
        now=START,
        plan_approved=True,
        capacity_limit=1,
    )
    return out.allowed


@pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
def test_dispatch_final_slot_race_real_db_two_processes() -> None:
    import multiprocessing
    from pathlib import Path

    import psycopg

    assert TEST_DB is not None
    migration = (
        Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0060_dispatch_claims.sql"
    )
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(migration.read_text())
        conn.execute("TRUNCATE dispatch_claims")
    with multiprocessing.get_context("fork").Pool(2) as pool:
        winners = pool.map(_pg_dispatch_race, ["proc-a-task", "proc-b-task"])
    assert sum(1 for w in winners if w) == 1


# ---- item 7: acceptance shape, end-to-end over fakes --------------------------------------


def test_acceptance_shape_held_pr_running_task_receipt_then_s2() -> None:
    terminal_store = cp.InMemoryTerminalStore()
    s1 = decision(1)
    held_task = task(s1, 7, status="in_progress")
    running_task = task(s1, None, status="in_progress", title="Still running")
    # Before S1's terminal receipt: S2 does not plan (in flight).
    before = gr.may_plan_next(
        gr.PlanningFacts(tenant_id=T, project="demo", predecessor=s1, in_flight=True)
    )
    assert not before.allowed
    # S1's terminal receipt commits (floor + audit + lead linked).
    receipt = terminal_receipt(s1)
    terminal_store.put_terminal(receipt)
    after = gr.may_plan_next(facts_for(s1))
    assert after.allowed and after.released_by_receipt and after.stamp is None
    # S2 plans: the held PR is a read-only carry-over + spent capacity.
    carries = gr.build_carry_overs(
        decision=s1, tasks=[held_task, running_task],
        pr_states={7: "open"}, pr_heads={7: "held-head"}, repo="o/r",
        owner_gated_prs={7},
    )  # fmt: skip
    assert carries[0].state == "owner_gated" and carries[0].head_at_close == "held-head"
    assert gr.carried_capacity_spent(carries) >= 1
    s2_plan = gr.stamp_prior_close(plan(), after)
    assert s2_plan.prior_close_unverified is False  # receipt-released: no stamp
    # S2 dispatches only after S2's OWN approval; overlapping workers
    # produce no duplicate external effects.
    store = gr.InMemoryDispatchClaimStore()
    effects: list[str] = []
    unapproved = gr.attempt_dispatch(
        store=store, identity=ident("s2-t1", plan_decision_id=str(decision(2).id)),
        holder="w1", now=START, plan_approved=False, carried=carries,
        effect=lambda c: effects.append("x"),
    )  # fmt: skip
    assert not unapproved.allowed and effects == []
    plan_id = str(decision(2).id)
    first = gr.attempt_dispatch(
        store=store, identity=ident("s2-t1", plan_decision_id=plan_id), holder="w1",
        now=START, plan_approved=True, carried=carries, capacity_limit=3,
        effect=lambda c: effects.append("s2-t1"),
    )  # fmt: skip
    dupe = gr.attempt_dispatch(
        store=store, identity=ident("s2-t1", plan_decision_id=plan_id), holder="w2",
        now=START, plan_approved=True, carried=carries, capacity_limit=3,
        effect=lambda c: effects.append("dupe"),
    )  # fmt: skip
    assert first.allowed and not dupe.allowed and effects == ["s2-t1"]
    # The carried PR merges during S2: S1's fulfillment gains exactly
    # one credit; S2's floor counts 0 from it (checked in the credit
    # test above via compute_floor on S2's own tasks).
    credit = gr.credit_carried_merge(
        terminal=terminal_store, carry=carries[0], head_at_merge="held-head",
        merge_sha="merge-sha", merged_at=START + timedelta(hours=2),
    )  # fmt: skip
    assert credit is not None and credit.decision_id == str(s1.id)
    assert (
        gr.credit_carried_merge(
            terminal=terminal_store,
            carry=carries[0],
            head_at_merge="held-head",
            merge_sha="merge-sha",
            merged_at=START + timedelta(hours=2),
        )
        is None
    )
    assert (
        len(terminal_store.fulfillments_for(tenant_id=T, project="demo", decision_id=str(s1.id)))
        == 1
    )
    # S1's terminal receipt was never rewritten by the late merge.
    after_receipt = terminal_store.terminal_for(tenant_id=T, project="demo", decision_id=str(s1.id))
    assert (
        after_receipt is not None and after_receipt.model_dump_json() == receipt.model_dump_json()
    )



def test_typed_episode_projection_never_authorizes_legacy_release() -> None:
    d = decision(1)
    q = _release_question(d, cp.RELEASE_QUESTION_MARKER, "Yes")
    q.owner_answer_episode = {"version": 1, "revision": "a" * 64}
    roundtrip = QuestionRecord.model_validate(q.model_dump(mode="json"))
    assert roundtrip.owner_answer_episode is not None
    assert not gr.owner_answer_releases([roundtrip], d.id, project=d.project)
    assert gr.may_plan_next(facts_for(d)).released_by_receipt
