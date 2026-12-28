"""PR-D3b: receipt integrity — verified lead linkage, terminal grace
exhaustion, SHA-verified late merges, and the dedicated-close floor
target (Dot's defect-observation probes from comments 104/105/114,
checked in as regression tests).

(i) A lead id must RESOLVE in the lead store for its exact scope —
    the ``sprint-lead-<decision>-`` prefix alone verifies nothing, and
    a no-op is legitimate only for a named structured reason code.
(ii) Grace exhaustion means TERMINAL only when the sprint counts
    closed; a floor receipt with an unfinished lead lands the
    explicit unverified exit (owner question), never a silent stop.
(iii) A late merge with no merge SHA / head read back from GitHub is
    never credited; a verified late merge is recorded as delivered
    late and never flips the at-close verdict to met.
Rider: the dedicated close's filtered store must compute the same
    floor target as the full sweep (prior S1 + current S4 -> 2).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from minions.activity import ActivityEntry
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord
from minions.models.task import Task
from minions.scheduled.scheduler import _lead_info_satisfies, closed_close_sprints
from minions.scheduled.sprint_close import FilteredStore
from minions.sprint_audit import close_pass as cp
from minions.sprint_audit.floor import FloorResult, evaluate_floors
from minions.sprint_audit.value_check import evidence_from_records
from minions.sprints.window import SprintWindow

T = "11111111-1111-1111-1111-111111111111"
START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
WINDOW = SprintWindow(START, START + timedelta(hours=1))


def decision(n: int, *, project: str = "go-tally") -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project=project, title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=DecisionStatus.EXECUTED, sprint_number=n,
        tenant_id=T, proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=START, resolved_at=START,
    )  # fmt: skip


def lead_entry(d: Decision, run_id: str, *, section: str = "snapshot") -> ActivityEntry:
    return ActivityEntry(
        timestamp=START, event="sprint_lead", run_id=run_id, crew="sprint_lead",
        project=d.project, decision_id=str(d.id), agents=("product_owner",),
        tenant_id=T, extra={"section": section},
    )  # fmt: skip


def deps_for(**overrides: Any) -> cp.CloseDeps:
    base: dict[str, Any] = {
        "receipts": cp.InMemoryReceiptStore(),
        "claims": cp.InMemoryClaimStore(),
        "terminal": cp.InMemoryTerminalStore(),
    }
    base.update(overrides)
    return cp.CloseDeps(**base)


# ---- (i) lead linkage verifies, not prefix-matches ------------------------------


def test_prefix_shaped_lead_id_that_is_not_in_the_lead_store_verifies_nothing() -> None:
    d = decision(1)
    fabricated = cp.lead_snapshot_id(d.id, 99)  # right prefix, never written
    real = cp.lead_snapshot_id(d.id, 0)
    entries = [lead_entry(d, real)]
    known = cp.lead_snapshot_ids_from_entries(
        entries, tenant_id=T, project=d.project, decision_id=d.id
    )
    assert known == {real}
    # The fabricated id does not resolve: no release.
    assert not cp.written_ids_link_lead([fabricated], d.id, known_lead_ids=known)
    assert not _lead_info_satisfies(
        ("evaluated", [fabricated], ""), str(d.id), known_lead_ids=known
    )
    # The real snapshot id resolves.
    assert cp.written_ids_link_lead([real], d.id, known_lead_ids=known)
    # An empty lookup (unreadable store) fails closed.
    assert not cp.written_ids_link_lead([real], d.id, known_lead_ids=set())


def test_lead_lookup_is_scoped_to_tenant_project_decision_and_snapshot_section() -> None:
    d = decision(1)
    mine = cp.lead_snapshot_id(d.id, 0)
    entries = [
        lead_entry(d, mine),
        # A decision-section entry is not a snapshot, even for this sprint.
        lead_entry(d, cp.lead_snapshot_id(d.id, 0) + "-x", section="decision"),
    ]
    # Same id claimed under another project scope resolves nothing.
    assert (
        cp.lead_snapshot_ids_from_entries(
            entries, tenant_id=T, project="other-project", decision_id=d.id
        )
        == set()
    )
    known = cp.lead_snapshot_ids_from_entries(
        entries, tenant_id=T, project=d.project, decision_id=d.id
    )
    assert known == {mine}


def test_closed_close_sprints_rejects_a_fabricated_lead_id_with_the_store_lookup() -> None:
    d = decision(1)
    rows = [(T, d.project, str(d.id), "floor")]
    key = (T, d.project, str(d.id))
    fabricated = cp.lead_snapshot_id(d.id, 7)
    real = cp.lead_snapshot_id(d.id, 0)
    info = {key: ("evaluated", [fabricated], "")}
    assert closed_close_sprints(rows, info, lead_ids_for=lambda _k: {real}) == set()
    info = {key: ("evaluated", [real], "")}
    assert closed_close_sprints(rows, info, lead_ids_for=lambda _k: {real}) == {key}


def test_free_text_noop_releases_nothing_but_a_named_code_does() -> None:
    # Dot's probe: "no-op: missing evidence" released planning under the
    # prefix rule. Free text is not a legitimate no-op any more.
    assert not cp.is_legitimate_noop("no-op: missing evidence")
    assert not cp.is_legitimate_noop("no-op: nothing to lead")
    assert not cp.is_legitimate_noop("no-op:")
    assert not _lead_info_satisfies(("evaluated", [], "no-op: missing evidence"), "d1")
    # Named structured codes are legitimate.
    assert cp.is_legitimate_noop("no-op: no-tasks — sprint has no tasks")
    assert cp.is_legitimate_noop("no-op: steering-no-change — no candidate passed")
    assert _lead_info_satisfies(("evaluated", [], "no-op: no-tasks — nothing to lead"), "d1")
    receipt = cp.StageReceipt(
        tenant_id=T, project="go-tally", decision_id="d1", window_start=START,
        window_end=WINDOW.end, phase="terminal", stage="lead", outcome="evaluated",
        reason="no-op: missing evidence",
    )  # fmt: skip
    assert not cp.lead_receipt_satisfies(receipt)


# ---- (ii) grace exhaustion must mean terminal -----------------------------------


def _floor_terminal(deps: cp.CloseDeps, d: Decision) -> cp.TerminalReceipt:
    receipt = cp.build_terminal_receipt(
        decision=d,
        window=WINDOW,
        floor=FloorResult(
            crew_ready=1,
            merged=0,
            waiting_on_owner=1,
            target=2,
            basis="crew_ready",
            verdict="below_floor",
            ready_prs=(7,),
            merged_prs=(),
        ),  # fmt: skip
        tasks=[],
        prs=[],
        now=WINDOW.end,
    )
    deps.terminal.put_terminal(receipt)
    return receipt


def test_grace_exhaustion_with_a_half_finished_close_files_the_owner_question() -> None:
    saved: list[QuestionRecord] = []
    calls: dict[str, int] = {}
    stages: dict[str, Any] = {}
    for name in cp.STAGES:

        def make(name: str = name) -> Any:
            def fn(_ctx: cp.CloseContext) -> cp.StageResult:
                calls[name] = calls.get(name, 0) + 1
                return cp.StageResult(outcome="evaluated", written_ids=(f"{name}-rec",))

            return fn

        stages[name] = make()
    deps = deps_for(
        stages=stages,
        save_question=saved.append,
        questions=saved,
        close_attempts_for=lambda _d: cp.MAX_CLOSE_ATTEMPTS,
    )
    d = decision(1)
    receipt = _floor_terminal(deps, d)  # floor receipt exists; lead never finished
    before = receipt.model_dump_json()
    report = cp.run_close_visit(
        deps=deps, decisions=[d], visit="grace",
        now=WINDOW.end + timedelta(days=10), window_for=lambda _d: WINDOW,
    )  # fmt: skip
    # The chain did not re-run, the receipt is byte-identical — and the
    # exhaustion did NOT pass silently: exactly one owner question.
    assert calls == {}
    after = deps.terminal.terminal_for(tenant_id=T, project=d.project, decision_id=str(d.id))
    assert after is not None and after.model_dump_json() == before
    assert len(saved) == 1 and "release planning anyway" in saved[0].question
    assert report.questions_filed  # visibly handled, not silently closed


def test_grace_exhaustion_with_a_finished_close_stays_quiet() -> None:
    saved: list[QuestionRecord] = []
    deps = deps_for(
        save_question=saved.append,
        questions=saved,
        close_attempts_for=lambda _d: cp.MAX_CLOSE_ATTEMPTS,
    )
    d = decision(1)
    _floor_terminal(deps, d)
    deps.receipts.put(
        cp.StageReceipt(
            tenant_id=T,
            project=d.project,
            decision_id=str(d.id),
            window_start=WINDOW.start,
            window_end=WINDOW.end,
            phase="terminal",
            stage="lead",
            outcome="evaluated",
            written_ids=[cp.lead_snapshot_id(d.id, 0)],
        )  # fmt: skip
    )
    report = cp.run_close_visit(
        deps=deps, decisions=[d], visit="grace",
        now=WINDOW.end + timedelta(days=10), window_for=lambda _d: WINDOW,
    )  # fmt: skip
    assert saved == [] and report.questions_filed == []


# ---- (iii) no-SHA late merges never credit ---------------------------------------


def _closed_deps_with_late(record: cp.Fulfillment) -> tuple[cp.CloseDeps, Decision]:
    d = decision(1)
    deps = deps_for()
    _floor_terminal(deps, d)
    deps.receipts.put(
        cp.StageReceipt(
            tenant_id=T,
            project=d.project,
            decision_id=str(d.id),
            window_start=WINDOW.start,
            window_end=WINDOW.end,
            phase="terminal",
            stage="lead",
            outcome="evaluated",
            written_ids=[cp.lead_snapshot_id(d.id, 0)],
        )  # fmt: skip
    )
    deps.late_merges_for = lambda _d, _r: [record]  # type: ignore[method-assign]
    return deps, d


def test_late_merge_without_sha_or_head_is_never_appended() -> None:
    d0 = decision(1)
    receipt_id = cp.terminal_receipt_id(T, d0.project, str(d0.id))
    for head, sha in (("", ""), ("head-abc", ""), ("", "merge-def")):
        record = cp.Fulfillment(
            tenant_id=T, project=d0.project, decision_id=str(d0.id), pr_number=7,
            head_at_merge=head, merge_sha=sha,
            merged_at=WINDOW.end + timedelta(hours=2), terminal_receipt_id=receipt_id,
        )  # fmt: skip
        deps, d = _closed_deps_with_late(record)
        report = cp.run_close_visit(
            deps=deps, decisions=[d], visit="grace",
            now=WINDOW.end + timedelta(days=1), window_for=lambda _d: WINDOW,
        )  # fmt: skip
        assert report.fulfillments_written == []
        assert (
            deps.terminal.fulfillments_for(tenant_id=T, project=d.project, decision_id=str(d.id))
            == []
        )


def _floor_entry(d: Decision) -> ActivityEntry:
    return ActivityEntry(
        timestamp=WINDOW.end, event="sprint_floor", run_id=f"sprint-floor-{d.id}-0",
        crew="sprint_audit", project=d.project, decision_id=str(d.id), agents=(),
        tenant_id=T,
        extra={
            "crew_ready": 1, "merged": 0, "waiting_on_owner": 1, "target": 1,
            "basis": "merged", "verdict": "below_floor", "closed": True,
            "ready_prs": [7], "merged_prs": [],
        },
    )  # fmt: skip


def _fulfillment(d: Decision, *, head: str, sha: str) -> cp.Fulfillment:
    return cp.Fulfillment(
        tenant_id=T, project=d.project, decision_id=str(d.id), pr_number=7,
        head_at_merge=head, merge_sha=sha, merged_at=WINDOW.end + timedelta(hours=2),
        terminal_receipt_id="receipt-1",
    )  # fmt: skip


def test_no_sha_fulfillment_credits_nothing_in_the_value_evidence() -> None:
    d = decision(1)
    evidence = evidence_from_records(
        decision=d, floor_entry=_floor_entry(d),
        fulfillments=[_fulfillment(d, head="", sha="")],
    )  # fmt: skip
    assert evidence is not None and evidence.floor is not None
    assert evidence.delivered_late == () and evidence.fulfilled_prs == ()
    assert evidence.floor.merged == 0 and evidence.floor.verdict == "below_floor"


def test_verified_late_merge_is_delivered_late_and_never_flips_the_verdict() -> None:
    d = decision(1)
    evidence = evidence_from_records(
        decision=d, floor_entry=_floor_entry(d),
        fulfillments=[_fulfillment(d, head="head-abc", sha="merge-def")],
    )  # fmt: skip
    assert evidence is not None and evidence.floor is not None
    assert evidence.delivered_late == (7,)
    # Sidd's rule: the late merge does not erase the original miss.
    assert evidence.floor.merged == 0 and evidence.floor.merged_prs == ()
    assert evidence.floor.verdict == "below_floor"


# ---- rider: dedicated-close target equals the sweep's target ---------------------


class _GH:
    def __init__(self, prs: dict[int, tuple[bool, str]]) -> None:
        self.prs = prs

    def get_pull_request(self, n: int) -> Any:
        merged, head = self.prs[n]
        return SimpleNamespace(merged=merged, head_sha=head)

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return [{"filename": "src/a.py", "additions": 40, "deletions": 2, "patch": "@@\n+x"}]


def _verdict() -> SimpleNamespace:
    gates = {"ci": True, "reviewers_on_sha": True, "secret_scan": True}
    return SimpleNamespace(gates=[SimpleNamespace(name=k, passed=v) for k, v in gates.items()])


def test_filtered_store_exposes_the_complete_history() -> None:
    first, later = decision(1), decision(4)
    full = SimpleNamespace(list_all=lambda: [first, later])
    filtered = FilteredStore(full, [later])
    assert filtered.list_all() == [later]  # the write/claim set stays filtered
    assert filtered.all_decisions() == [first, later]  # the history read is complete


def test_dedicated_close_target_equals_the_sweep_target() -> None:
    # Dot's probe shape: prior S1 + current S4, one qualifying merged PR.
    first, later = decision(1), decision(4)
    t = Task(
        decision_id=later.id, project=later.project, category="feature", title="t",
        description="d", owner_role="engineer", status="review", pr_number=7,
        pr_url="https://github.com/o/r/pull/7", payload={},
    )  # fmt: skip
    window = SprintWindow(START - timedelta(hours=1), START + timedelta(hours=1))

    def run(decisions: list[Decision], **kw: Any) -> list[FloorResult]:
        return evaluate_floors(
            decisions=decisions,
            tasks_for=lambda _d: [t],
            github_for=lambda _d: _GH({7: (True, "abc123")}),
            questions=[],
            save_question=lambda _q: None,
            run_for=lambda _t: None,
            verdict_for=lambda _d, _n, _h: _verdict(),
            crew_merging_for=lambda _d: True,
            is_closed=lambda _d, _t: False,
            window_for=lambda _d: window,
            record=lambda _e: None,
            now=START,
            **kw,
        )

    # Results come back in candidate (input) order: S4 is second.
    sweep = run([first, later])
    assert len(sweep) == 2 and sweep[0].target == 1
    # The dedicated close path: the claimed write target is S4 only,
    # the ordinal history is read separately from the full store —
    # exactly the seam _evaluate_sprint_floors uses.
    full = SimpleNamespace(list_all=lambda: [first, later])
    filtered = FilteredStore(full, [later])
    dedicated = run(
        filtered.list_all(),
        first_sprint_from=getattr(filtered, "all_decisions", filtered.list_all)(),
    )
    assert dedicated[0].target == sweep[1].target == 2
    assert dedicated[0].verdict == sweep[1].verdict
