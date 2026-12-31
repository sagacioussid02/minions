"""#807 strict: a proposal is withdrawn as a duplicate only on positive,
pinned, machine-checkable evidence. Everything short of that stays advice.

Fixtures from Dot's pre-review acceptance note (Dec 31, 00:56Z): stub export,
no checks, base-only, comment-only match, mixed work, head changed between
reads, duplicate name, foreign baseline, race with owner approval, and
feature vs fix."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from minions.approval.store import DecisionStore
from minions.crews.already_on_main import (
    DUPLICATE_MARKER,
    MAX_TREE_FILES,
    PinnedTree,
    proven_duplicates,
)
from minions.crews.test_evidence import HeadTestEvidence, tree_digest_for
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan, WorkCheck
from minions.scheduled.proposal_lifecycle import (
    WITHDRAWN_PREFIX,
    ProposalContext,
    prior_duplicate_shas,
    revalidation_reasons,
    run_proposal_lifecycle,
)

NOW = datetime(2026, 12, 31, 7, 0, tzinfo=UTC)
SHA = "a" * 40
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

IMPL = 'export function formatMoney(cents: number): string {\n  return "$" + (cents / 100).toFixed(2);\n}\n'
TEST = 'import { formatMoney } from "./formatMoney";\ntest("formatMoney", () => {});\n'
INDEX = 'export { formatMoney } from "./formatMoney";\n'
TREE: dict[str, str] = {
    "src/formatMoney.ts": IMPL,
    "src/formatMoney.test.ts": TEST,
    "src/index.ts": INDEX,
    "README.md": "# ts-tally\n\n`formatMoney(1234)` gives `$12.34`.\n",
}


def _knowledge(**over: Any) -> dict[str, Any]:
    k: dict[str, Any] = {
        "enabled": True,
        "pinned_verified": True,
        "project_id": PROJECT_ID,
        "baseline_id": "b-1",
        "generation": 1,
        "repo_sha": SHA,
    }
    k.update(over)
    return k


def _feature(**over: Any) -> PlanItem:
    fields: dict[str, Any] = {
        "title": "Add formatMoney",
        "files": ["src/formatMoney.ts", "src/formatMoney.test.ts"],
        "adds_symbols": ["formatMoney"],
        "checks": [
            WorkCheck(kind="exports", arg="formatMoney"),
            WorkCheck(kind="base_tests_pass"),
            WorkCheck(kind="test_passes", arg="formatMoney"),
        ],
    }
    fields.update(over)
    return PlanItem(**fields)


def _plan(*features: PlanItem, bugs: tuple[PlanItem, ...] = (), **k: Any) -> StructuredSprintPlan:
    return StructuredSprintPlan(
        goal="g", features=list(features), bugs=list(bugs), knowledge=_knowledge(**k)
    )


def _tree(files: dict[str, str] | None = None, *, head_after: str | None = SHA) -> PinnedTree:
    files = TREE if files is None else files
    return PinnedTree(
        project_id=PROJECT_ID,
        sha=SHA,
        read_file=files.get,
        files=tuple(files),
        head_after=head_after,
    )


def _evidence(
    files: dict[str, str] | None = None, *, passed: frozenset[str] = frozenset({"formatMoney"})
) -> HeadTestEvidence:
    files = TREE if files is None else files
    return HeadTestEvidence(
        tested_sha=SHA,
        tree_digest=tree_digest_for(files.items(), tested_sha=SHA),
        suite_passed=True,
        base_coverage_complete=True,
        passed=passed,
    )


# ---- the proof ---------------------------------------------------------------


def test_a_feature_whose_every_check_passes_at_the_pinned_commit_is_proven() -> None:
    proofs = proven_duplicates(_plan(_feature()), _tree(), _evidence())
    assert [p.title for p in proofs] == ["Add formatMoney"]
    assert proofs[0].sha == SHA
    assert "test formatMoney passed" in proofs[0].checks


def test_no_evidence_or_no_pinned_tree_proves_nothing() -> None:
    assert proven_duplicates(_plan(_feature()), _tree(), None) == []
    assert proven_duplicates(_plan(_feature()), None, _evidence()) == []


def test_a_stub_export_with_no_passing_test_is_not_proven() -> None:
    stub = {**TREE, "src/formatMoney.ts": 'export function formatMoney(c: number) { return ""; }\n'}
    # The declaration is there, but no receipt says the named test passed.
    assert (
        proven_duplicates(_plan(_feature()), _tree(stub), _evidence(stub, passed=frozenset())) == []
    )


def test_an_order_with_no_checks_is_not_proven() -> None:
    assert proven_duplicates(_plan(_feature(checks=[])), _tree(), _evidence()) == []


def test_a_base_suite_check_alone_is_not_proven() -> None:
    item = _feature(
        checks=[WorkCheck(kind="base_tests_pass"), WorkCheck(kind="exports", arg="formatMoney")]
    )
    assert proven_duplicates(_plan(item), _tree(), _evidence()) == []


def test_a_file_contains_match_only_in_a_comment_is_not_proven() -> None:
    files = {**TREE, "src/formatMoney.ts": IMPL + "// TODO: currency symbol option\n"}
    item = _feature(
        checks=[
            WorkCheck(kind="test_passes", arg="formatMoney"),
            WorkCheck(
                kind="file_contains", arg="src/formatMoney.ts", text="currency symbol option"
            ),
        ]
    )
    assert proven_duplicates(_plan(item), _tree(files), _evidence(files)) == []
    trailing = {**TREE, "src/formatMoney.ts": IMPL + "const x = 1; // currency symbol option\n"}
    assert proven_duplicates(_plan(item), _tree(trailing), _evidence(trailing)) == []


def test_a_file_contains_match_in_code_counts() -> None:
    item = _feature(
        checks=[
            WorkCheck(kind="test_passes", arg="formatMoney"),
            WorkCheck(kind="file_contains", arg="src/formatMoney.ts", text="toFixed(2)"),
        ]
    )
    assert len(proven_duplicates(_plan(item), _tree(), _evidence())) == 1


def test_a_named_test_that_failed_or_was_skipped_is_not_proven() -> None:
    skipped = HeadTestEvidence(
        tested_sha=SHA,
        tree_digest=tree_digest_for(TREE.items(), tested_sha=SHA),
        suite_passed=True,
        base_coverage_complete=True,
        skipped=frozenset({"formatMoney"}),
    )
    assert proven_duplicates(_plan(_feature()), _tree(), skipped) == []


def test_the_head_changed_between_reads_is_not_proven() -> None:
    assert proven_duplicates(_plan(_feature()), _tree(head_after="b" * 40), _evidence()) == []
    # The plan read another commit than the one the evidence is for.
    assert proven_duplicates(_plan(_feature(), repo_sha="c" * 40), _tree(), _evidence()) == []


def test_evidence_for_another_tree_is_not_proven() -> None:
    other = {**TREE, "README.md": "changed\n"}
    assert proven_duplicates(_plan(_feature()), _tree(), _evidence(other)) == []
    moved = HeadTestEvidence(
        tested_sha="d" * 40,
        tree_digest=tree_digest_for(TREE.items(), tested_sha=SHA),
        suite_passed=True,
        base_coverage_complete=True,
        passed=frozenset({"formatMoney"}),
    )
    assert proven_duplicates(_plan(_feature()), _tree(), moved) == []


def test_a_foreign_or_unverified_baseline_is_not_proven() -> None:
    assert proven_duplicates(_plan(_feature(), project_id="other"), _tree(), _evidence()) == []
    assert proven_duplicates(_plan(_feature(), pinned_verified=False), _tree(), _evidence()) == []
    assert proven_duplicates(_plan(_feature(), baseline_id=""), _tree(), _evidence()) == []
    assert proven_duplicates(_plan(_feature(), generation="1"), _tree(), _evidence()) == []
    off = StructuredSprintPlan(goal="g", features=[_feature()], knowledge={"enabled": False})
    assert proven_duplicates(off, _tree(), _evidence()) == []


def test_a_duplicate_name_across_orders_proves_neither() -> None:
    twin = _feature(title="Add formatMoney helper", files=["src/index.ts", "src/formatMoney.ts"])
    assert proven_duplicates(_plan(_feature(), twin), _tree(), _evidence()) == []


def test_a_symbol_exported_only_by_another_module_is_not_proven() -> None:
    files = {**TREE, "src/money.ts": "export const unrelated = 1;\n"}
    item = _feature(files=["src/money.ts"])
    assert proven_duplicates(_plan(item), _tree(files), _evidence(files)) == []


def test_a_re_export_is_unknown_not_proven() -> None:
    item = _feature(files=["src/index.ts"])
    assert proven_duplicates(_plan(item), _tree(), _evidence()) == []


def test_a_fix_is_never_proven_even_when_its_checks_pass() -> None:
    plan = _plan(bugs=(_feature(title="Fix formatMoney rounding"),))
    assert proven_duplicates(plan, _tree(), _evidence()) == []


def test_a_tree_too_large_to_digest_is_unknown() -> None:
    big = {**TREE, **{f"f{i}.txt": "x" for i in range(MAX_TREE_FILES)}}
    assert proven_duplicates(_plan(_feature()), _tree(big), _evidence(big)) == []


# ---- the sweep -----------------------------------------------------------------


def _proposal(plan: StructuredSprintPlan, sprint: int = 4) -> Decision:
    d = Decision(
        project="ts-tally",
        type=DecisionType.FEATURE,
        summary=f"Sprint {sprint} proposal for ts-tally",
        rationale="r",
        diff_or_plan="plan",
        proposer_role="manager",
        proposer_agent_id="manager@ts-tally",
        proposer_display_name="m",
        sprint_number=sprint,
        structured_plan=plan,
        tenant_id="t1",
    )
    d.created_at = NOW - timedelta(hours=1)
    return d


class _Sent:
    def __init__(self) -> None:
        self.mail: list[tuple[str, str]] = []
        self.events: list[tuple[str, dict[str, object]]] = []

    def notify(self, subject: str, body: str) -> None:
        self.mail.append((subject, body))

    def record(self, event: str, d: Decision, extra: dict[str, object]) -> None:
        self.events.append((event, extra))


def _ctx(**over: Any) -> ProposalContext:
    fields: dict[str, Any] = {
        "profile": None,
        "knowledge_on": True,
        "pinned": _tree(),
        "evidence": _evidence(),
        "prior_duplicate_shas": frozenset(),
    }
    fields.update(over)
    return ProposalContext(**fields)


def _sweep(store: DecisionStore, ds: list[Decision], ctx: ProposalContext, sent: _Sent) -> Any:
    return run_proposal_lifecycle(
        ds, context_for=lambda _d: ctx, store=store, notify=sent.notify, record=sent.record, now=NOW
    )


def test_a_proven_duplicate_is_withdrawn_once_with_a_bounded_marker(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "d.json")
    d = _proposal(_plan(_feature()))
    store.save(d)
    sent = _Sent()
    result = _sweep(store, [d], _ctx(), sent)
    assert len(result.withdrawn) == 1
    closed = store.get(d.id)
    assert closed is not None and closed.status is DecisionStatus.TIMED_OUT
    assert closed.resolved_reason is not None
    assert closed.resolved_reason.startswith(WITHDRAWN_PREFIX)
    extra = closed.__pydantic_extra__ or {}
    assert extra["duplicate_marker"] == DUPLICATE_MARKER
    assert extra["already_on_main"] == {
        "sha": SHA,
        "orders": ["Add formatMoney"],
        "baseline_id": "b-1",
        "generation": 1,
    }
    assert len(sent.mail) == 1 and "already on the default branch" in sent.mail[0][1]
    assert sent.events[0][1]["duplicate_marker"] == DUPLICATE_MARKER


def test_a_re_mint_at_the_same_commit_goes_to_the_owner_not_round_a_loop(
    tmp_path: Path,
) -> None:
    store = DecisionStore(tmp_path / "d.json")
    first = _proposal(_plan(_feature()))
    store.save(first)
    _sweep(store, [first], _ctx(), _Sent())
    shas = prior_duplicate_shas(store.list_all(), "ts-tally", "t1")
    assert shas == frozenset({SHA})
    again = _proposal(_plan(_feature()), sprint=5)
    store.save(again)
    sent = _Sent()
    result = _sweep(store, [again], _ctx(prior_duplicate_shas=shas), sent)
    assert result.withdrawn == [] and sent.mail == []
    still = store.get(again.id)
    assert still is not None and still.status is DecisionStatus.PENDING
    # Another project's marker, or another tenant's, is not this one's bound.
    assert prior_duplicate_shas(store.list_all(), "go-tally", "t1") == frozenset()
    assert prior_duplicate_shas(store.list_all(), "ts-tally", "t2") == frozenset()


def test_unknown_bound_never_withdraws(tmp_path: Path) -> None:
    d = _proposal(_plan(_feature()))
    assert revalidation_reasons(d, _ctx(prior_duplicate_shas=None)) == []


def test_mixed_work_lists_only_the_duplicate_and_the_rest_survives_the_re_mint(
    tmp_path: Path,
) -> None:
    store = DecisionStore(tmp_path / "d.json")
    valid = PlanItem(
        title="Add a README example",
        files=["README.md"],
        checks=[WorkCheck(kind="file_contains", arg="README.md", text="formatMoney(-5)")],
    )
    d = _proposal(_plan(_feature(), valid))
    store.save(d)
    _sweep(store, [d], _ctx(), _Sent())
    closed = store.get(d.id)
    assert closed is not None
    assert (closed.__pydantic_extra__ or {})["already_on_main"]["orders"] == ["Add formatMoney"]
    # The re-mint proposes the valid order again; at this commit it stays
    # pending for the owner, whatever else it carries.
    remint = _proposal(_plan(_feature(), valid), sprint=5)
    store.save(remint)
    shas = prior_duplicate_shas(store.list_all(), "ts-tally", "t1")
    _sweep(store, [remint], _ctx(prior_duplicate_shas=shas), _Sent())
    kept = store.get(remint.id)
    assert kept is not None and kept.status is DecisionStatus.PENDING
    assert kept.structured_plan is not None
    titles = [i.title for i in kept.structured_plan.features]
    assert titles == ["Add formatMoney", "Add a README example"]


def test_an_owner_approval_during_the_read_stands(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "d.json")
    d = _proposal(_plan(_feature()))
    store.save(d)

    def context_for(_d: Decision) -> ProposalContext:
        store.update_status(d.id, DecisionStatus.APPROVED, "owner")
        return _ctx()

    sent = _Sent()
    result = run_proposal_lifecycle(
        [d], context_for=context_for, store=store, notify=sent.notify, record=sent.record, now=NOW
    )
    assert result.withdrawn == [] and sent.mail == []
    after = store.get(d.id)
    assert after is not None and after.status is DecisionStatus.APPROVED


def test_a_plan_changed_during_the_read_is_not_withdrawn(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "d.json")
    d = _proposal(_plan(_feature()))
    store.save(d)

    def context_for(_d: Decision) -> ProposalContext:
        # Proposal content is kept on save, so rewrite the stored record
        # itself, as another writer would.
        path = tmp_path / "d.json"
        data = json.loads(path.read_text())
        data[str(d.id)]["structured_plan"]["goal"] = "edited while the sweep read the repo"
        path.write_text(json.dumps(data))
        return _ctx()

    sent = _Sent()
    result = run_proposal_lifecycle(
        [d], context_for=context_for, store=store, notify=sent.notify, record=sent.record, now=NOW
    )
    assert result.withdrawn == [] and sent.mail == []
    after = store.get(d.id)
    assert after is not None and after.status is DecisionStatus.PENDING


def test_without_a_proof_the_proposal_is_left_byte_identical(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "d.json")
    d = _proposal(_plan(_feature()))
    store.save(d)
    before = (tmp_path / "d.json").read_bytes()
    _sweep(store, [d], _ctx(evidence=None), _Sent())
    assert (tmp_path / "d.json").read_bytes() == before


def test_a_minted_decision_records_the_baseline_it_read() -> None:
    from minions.scheduled.weekly_planning import _knowledge_record_stamp

    assert _knowledge_record_stamp(_plan(_feature())) == {
        "knowledge_baseline_id": "b-1",
        "knowledge_generation": 1,
    }
    off = StructuredSprintPlan(goal="g", knowledge={"enabled": False})
    assert _knowledge_record_stamp(off) == {}
    assert _knowledge_record_stamp(None) == {}
