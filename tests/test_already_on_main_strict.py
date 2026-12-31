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
    behaviour_identity,
    delivered_key,
    proven_duplicates,
)
from minions.crews.test_evidence import HeadTestEvidence, tree_digest_for
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan, WorkCheck
from minions.scheduled.proposal_lifecycle import (
    WITHDRAWN_PREFIX,
    ProposalContext,
    revalidation_reasons,
    run_proposal_lifecycle,
)

NOW = datetime(2026, 12, 31, 7, 0, tzinfo=UTC)
SHA = "a" * 40
TENANT = "t1"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
TEST_ID = "src/formatMoney.test.ts::formatMoney"
REPO = "minionsy/ts-tally"

IMPL = (
    "export function formatMoney(cents: number): string {\n"
    '  return "$" + (cents / 100).toFixed(2);\n'
    "}\n"
)
TEST = (
    'import { formatMoney } from "./formatMoney";\n'
    'test("formatMoney", () => {\n'
    '  expect(formatMoney(1234)).toBe("$12.34");\n'
    "});\n"
)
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
        "tenant_id": TENANT,
        "project_id": PROJECT_ID,
        "repo": REPO,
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
            WorkCheck(kind="test_passes", arg=TEST_ID),
        ],
    }
    fields.update(over)
    return PlanItem(**fields)


def _plan(*features: PlanItem, bugs: tuple[PlanItem, ...] = (), **k: Any) -> StructuredSprintPlan:
    return StructuredSprintPlan(
        goal="g", features=list(features), bugs=list(bugs), knowledge=_knowledge(**k)
    )


def _tree(
    files: dict[str, str] | None = None,
    *,
    delivered_for: tuple[PlanItem, ...] | None = None,
    **over: Any,
) -> PinnedTree:
    """The sweep's read. ``delivered_for``: the orders it found delivered and
    verified (with the test text they were verified with: ``files``)."""
    files = TREE if files is None else files
    items = (_feature(),) if delivered_for is None else delivered_for
    keys = {delivered_key(i, files, SHA) for i in items}
    fields: dict[str, Any] = {
        "tenant_id": TENANT,
        "project": "ts-tally",
        "project_id": PROJECT_ID,
        "repo": REPO,
        "sha": SHA,
        "baseline_id": "b-1",
        "generation": 1,
        "files": files,
        "head_after": SHA,
        "delivered": frozenset(keys),
    }
    fields.update(over)
    return PinnedTree(**fields)


def _evidence(files: dict[str, str] | None = None, **over: Any) -> HeadTestEvidence:
    files = TREE if files is None else files
    fields: dict[str, Any] = {
        "tested_sha": SHA,
        "tree_digest": tree_digest_for(files.items(), tested_sha=SHA),
        "suite_passed": True,
        "base_coverage_complete": True,
        "passed": frozenset({"formatMoney"}),
        "passed_ids": frozenset({TEST_ID}),
    }
    fields.update(over)
    return HeadTestEvidence(**fields)


# ---- the proof ---------------------------------------------------------------


def _none(
    plan: StructuredSprintPlan,
    files: dict[str, str] | None = None,
    ev: Any = None,
    **tree_over: Any,
) -> None:
    """Not proven, even with every order of ``plan`` counted as delivered
    (so the identity is never what fails here unless a test says so)."""
    tree_over.setdefault("delivered_for", tuple(plan.features))
    tree = _tree(files, **tree_over)
    assert proven_duplicates(plan, tree, ev if ev is not None else _evidence(files)) == []


def test_an_order_delivered_before_and_passing_now_is_proven() -> None:
    proofs = proven_duplicates(_plan(_feature()), _tree(), _evidence())
    assert [p.title for p in proofs] == ["Add formatMoney"]
    assert proofs[0].sha == SHA
    assert proofs[0].checks[0] == "base suite passed"
    assert f"test {TEST_ID} passed" in proofs[0].checks


def test_no_evidence_or_no_pinned_tree_proves_nothing() -> None:
    assert proven_duplicates(_plan(_feature()), _tree(), None) == []
    assert proven_duplicates(_plan(_feature()), None, _evidence()) == []


# Dot r2 #1: a test name and green receipts never establish the behaviour.


def test_an_order_never_delivered_is_not_proven_however_its_tests_look() -> None:
    assert proven_duplicates(_plan(_feature()), _tree(delivered_for=()), _evidence()) == []


def test_a_reworded_or_widened_order_is_not_the_delivered_one() -> None:
    delivered = _tree()  # the plain formatMoney order was delivered
    widened = _feature(
        title="Add formatMoney with negative rounding and currency options",
        acceptance_criteria="formatMoney(-5) rounds away from zero; a currency can be passed.",
    )
    assert proven_duplicates(_plan(widened), delivered, _evidence()) == []
    assert behaviour_identity(widened) != behaviour_identity(_feature())


def test_the_identity_is_lossless() -> None:
    # Dot r3: case, spacing and every material field are part of the order.
    base = _feature(acceptance_criteria='Return "USD 1"')
    variants = [
        _feature(acceptance_criteria='Return "usd 1"'),
        _feature(acceptance_criteria='Return "USD  1"'),
        _feature(acceptance_criteria='Return "USD 1"', rationale="Needs multiple currencies"),
        _feature(acceptance_criteria='Return "USD 1"', symbols=["parseMoney"]),
        _feature(acceptance_criteria='Return "USD 1"', addresses_feedback=["fb-1"]),
        _feature(acceptance_criteria='Return "USD 1"', title="Add formatMoney "),
    ]
    delivered = _tree(delivered_for=(base,))
    assert len(proven_duplicates(_plan(base), delivered, _evidence())) == 1
    for v in variants:
        assert behaviour_identity(v) != behaviour_identity(base)
        assert proven_duplicates(_plan(v), delivered, _evidence()) == []


def test_a_test_rewritten_since_delivery_is_not_the_delivered_one() -> None:
    # Main now has a stub, a no-op named test and an unrelated sibling that
    # calls and asserts: the named receipt still passes, the order is not on main.
    now = {
        **TREE,
        "src/formatMoney.ts": 'export function formatMoney(c: number) { return ""; }\n',
        "src/formatMoney.test.ts": (
            'test("formatMoney", () => {});\n'
            'test("unrelated", () => { formatMoney(1); expect(true).toBe(true); });\n'
        ),
    }
    delivered = _tree().delivered  # remembered on the tree it was verified on
    tree = _tree(now, delivered=delivered)
    assert proven_duplicates(_plan(_feature()), tree, _evidence(now)) == []


def test_a_partial_revert_since_delivery_is_not_the_delivered_one() -> None:
    # The named positive-only test and the suite still pass; the negative
    # half of the accepted behaviour was reverted in the implementation.
    reverted = {
        **TREE,
        "src/formatMoney.ts": IMPL.replace("  return", '  if (cents < 0) return "";\n  return', 1),
    }
    delivered = _tree().delivered
    tree = _tree(reverted, delivered=delivered)
    assert proven_duplicates(_plan(_feature()), tree, _evidence(reverted)) == []


def test_a_newer_commit_is_unproven_even_with_the_same_files() -> None:
    newer = "e" * 40
    delivered = _tree().delivered  # verified at SHA
    tree = _tree(sha=newer, head_after=newer, delivered=delivered)
    plan = _plan(_feature(), repo_sha=newer)
    ev = _evidence(tested_sha=newer, tree_digest=tree_digest_for(TREE.items(), tested_sha=newer))
    assert proven_duplicates(plan, tree, ev) == []
    # The same read at the delivered commit is proven: only the commit differs.
    assert len(proven_duplicates(_plan(_feature()), _tree(), _evidence())) == 1


def test_a_bare_test_name_is_not_proven() -> None:
    _none(_plan(_feature(checks=[WorkCheck(kind="test_passes", arg="formatMoney")])))


def test_a_test_in_an_unrelated_file_is_not_proven() -> None:
    other = "src/unrelated.test.ts::formatMoney"
    files = {**TREE, "src/unrelated.test.ts": TEST}
    item = _feature(checks=[WorkCheck(kind="test_passes", arg=other)])
    _none(_plan(item), files, _evidence(files, passed_ids=frozenset({other})))


def test_a_name_that_also_skipped_or_failed_somewhere_is_not_proven() -> None:
    for field in ("skipped_ids", "failed_ids", "errored_ids"):
        _none(_plan(_feature()), ev=_evidence(**{field: frozenset({"src/o.test.ts::formatMoney"})}))
    _none(_plan(_feature()), ev=_evidence(skipped=frozenset({"formatMoney"})))
    _none(_plan(_feature()), ev=_evidence(passed_ids=frozenset()))


def test_a_red_or_unproven_base_suite_blocks_every_proof() -> None:
    only_test = _feature(checks=[WorkCheck(kind="test_passes", arg=TEST_ID)])
    _none(_plan(only_test), ev=_evidence(suite_passed=False))
    _none(_plan(only_test), ev=_evidence(base_coverage_complete=False))
    tree = _tree(delivered_for=(only_test,))
    assert len(proven_duplicates(_plan(only_test), tree, _evidence())) == 1


def test_an_order_with_no_checks_or_base_only_is_not_proven() -> None:
    _none(_plan(_feature(checks=[])))
    base_only = [WorkCheck(kind="base_tests_pass"), WorkCheck(kind="exports", arg="formatMoney")]
    _none(_plan(_feature(checks=base_only)))


def test_a_file_contains_match_only_in_a_comment_is_not_proven() -> None:
    item = _feature(
        checks=[
            WorkCheck(kind="test_passes", arg=TEST_ID),
            WorkCheck(
                kind="file_contains", arg="src/formatMoney.ts", text="currency symbol option"
            ),
        ]
    )
    for tail in ("// TODO: currency symbol option\n", "const x = 1; // currency symbol option\n"):
        _none(_plan(item), {**TREE, "src/formatMoney.ts": IMPL + tail})


def test_a_file_contains_match_in_code_counts() -> None:
    item = _feature(
        checks=[
            WorkCheck(kind="test_passes", arg=TEST_ID),
            WorkCheck(kind="file_contains", arg="src/formatMoney.ts", text="toFixed(2)"),
        ]
    )
    tree = _tree(delivered_for=(item,))
    assert len(proven_duplicates(_plan(item), tree, _evidence())) == 1


# Dot r1 #2 and r2 #2: scope and baseline binding.


def test_the_head_changed_between_reads_is_not_proven() -> None:
    _none(_plan(_feature()), head_after="b" * 40)
    _none(_plan(_feature(), repo_sha="c" * 40))  # the plan read another commit


def test_a_short_or_malformed_commit_is_not_proven() -> None:
    _none(_plan(_feature(), repo_sha="abc123"), sha="abc123", head_after="abc123")


def test_evidence_for_another_tree_or_commit_is_not_proven() -> None:
    _none(_plan(_feature()), ev=_evidence({**TREE, "README.md": "changed\n"}))
    _none(_plan(_feature()), ev=_evidence(tested_sha="d" * 40))
    _none(_plan(_feature()), ev=_evidence(tree_digest=""))
    _none(_plan(_feature()), ev=_evidence(tree_digest="not-a-digest"))


def test_a_baseline_the_sweep_did_not_select_is_not_proven() -> None:
    _none(_plan(_feature(), baseline_id="made-up"))
    _none(_plan(_feature(), generation=2))
    _none(_plan(_feature(), generation=True), generation=True)
    _none(_plan(_feature(), generation=-1), generation=-1)
    _none(_plan(_feature(), generation="1"))
    _none(_plan(_feature()), baseline_id="")


def test_another_repository_or_a_stamp_without_one_is_not_proven() -> None:
    _none(_plan(_feature()), repo="other/copy")
    _none(_plan(_feature(), repo="other/copy"))
    _none(_plan(_feature(), repo=None))  # a stamp from before #807
    _none(_plan(_feature(), repo=""), repo="")


def test_a_foreign_or_unverified_stamp_is_not_proven() -> None:
    _none(_plan(_feature(), project_id="other"))
    _none(_plan(_feature(), tenant_id="t2"))
    _none(_plan(_feature(), pinned_verified=False))
    _none(_plan(_feature()), project="")
    off = StructuredSprintPlan(goal="g", features=[_feature()], knowledge={"enabled": False})
    _none(off)


def test_a_duplicate_name_across_orders_proves_neither() -> None:
    twin = _feature(title="Add formatMoney helper", files=["src/index.ts", "src/formatMoney.ts"])
    _none(_plan(_feature(), twin))


def test_a_symbol_exported_only_by_another_module_is_not_proven() -> None:
    files = {**TREE, "src/money.ts": "export const unrelated = 1;\n"}
    _none(_plan(_feature(files=["src/money.ts", "src/formatMoney.test.ts"])), files)


def test_a_re_export_is_unknown_not_proven() -> None:
    _none(_plan(_feature(files=["src/index.ts", "src/formatMoney.test.ts"])))


def test_a_fix_is_never_proven_even_when_its_checks_pass() -> None:
    fix = _feature(title="Fix formatMoney rounding")
    _none(_plan(bugs=(fix,)), delivered_for=(fix,))


def test_a_tree_too_large_or_empty_is_unknown() -> None:
    big = {**TREE, **{f"f{i}.txt": "x" for i in range(MAX_TREE_FILES)}}
    _none(_plan(_feature()), big)
    assert (
        proven_duplicates(_plan(_feature()), _tree({}, delivered=_tree().delivered), _evidence({}))
        == []
    )


# ---- the sweep -----------------------------------------------------------------


def _proposal(plan: StructuredSprintPlan, sprint: int = 4, tenant: str = TENANT) -> Decision:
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
        tenant_id=tenant,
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
    }
    fields.update(over)
    return ProposalContext(**fields)


def _sweep(store: DecisionStore, ds: list[Decision], ctx: ProposalContext, sent: _Sent) -> Any:
    return run_proposal_lifecycle(
        ds, context_for=lambda _d: ctx, store=store, notify=sent.notify, record=sent.record, now=NOW
    )


def _saved(tmp_path: Path, *ds: Decision) -> DecisionStore:
    store = DecisionStore(tmp_path / "d.json")
    for d in ds:
        store.save(d)
    return store


def test_a_proven_duplicate_is_withdrawn_once_with_a_scoped_marker(tmp_path: Path) -> None:
    d = _proposal(_plan(_feature()))
    store = _saved(tmp_path, d)
    sent = _Sent()
    result = _sweep(store, [d], _ctx(), sent)
    assert len(result.withdrawn) == 1
    closed = store.get(d.id)
    assert closed is not None and closed.status is DecisionStatus.TIMED_OUT
    assert closed.resolved_reason is not None
    assert closed.resolved_reason.startswith(WITHDRAWN_PREFIX)
    extra = closed.__pydantic_extra__ or {}
    assert extra["duplicate_marker"] == DUPLICATE_MARKER
    assert extra["duplicate_key"] == f"{TENANT}:{PROJECT_ID}:{SHA}"
    assert extra["already_on_main"] == {
        "sha": SHA,
        "project_id": PROJECT_ID,
        "orders": ["Add formatMoney"],
        "baseline_id": "b-1",
        "generation": 1,
    }
    assert len(sent.mail) == 1 and "already on the default branch" in sent.mail[0][1]
    assert sent.events[0][1]["duplicate_marker"] == DUPLICATE_MARKER


def test_two_pending_proposals_in_one_sweep_close_once(tmp_path: Path) -> None:
    a, b = _proposal(_plan(_feature())), _proposal(_plan(_feature()), sprint=5)
    store = _saved(tmp_path, a, b)
    sent = _Sent()
    result = _sweep(store, [a, b], _ctx(), sent)
    assert len(result.withdrawn) == 1 and len(sent.mail) == 1
    statuses = sorted(store.get(x.id).status.value for x in (a, b))  # type: ignore[union-attr]
    assert statuses == ["pending", "timed_out"]


def test_a_later_sweep_at_the_same_commit_leaves_the_re_mint_to_the_owner(
    tmp_path: Path,
) -> None:
    first = _proposal(_plan(_feature()))
    store = _saved(tmp_path, first)
    _sweep(store, [first], _ctx(), _Sent())
    again = _proposal(_plan(_feature()), sprint=5)
    store.save(again)
    sent = _Sent()
    result = _sweep(store, [again], _ctx(), sent)  # a fresh sweep: the store holds the claim
    assert result.withdrawn == [] and sent.mail == []
    assert store.get(again.id).status is DecisionStatus.PENDING  # type: ignore[union-attr]


def test_the_claim_is_per_canonical_project_not_per_display_name(tmp_path: Path) -> None:
    first = _proposal(_plan(_feature()))
    store = _saved(tmp_path, first)
    _sweep(store, [first], _ctx(), _Sent())
    # Another project with the same display name, under its own canonical id.
    other_id = "33333333-3333-3333-3333-333333333333"
    other = _proposal(_plan(_feature(), project_id=other_id), sprint=9)
    store.save(other)
    pinned = _tree(project_id=other_id)
    result = _sweep(store, [other], _ctx(pinned=pinned), _Sent())
    assert len(result.withdrawn) == 1


def test_a_decision_of_another_tenant_or_with_knowledge_off_is_left_alone(
    tmp_path: Path,
) -> None:
    foreign = _proposal(_plan(_feature()), tenant="t2")
    store = _saved(tmp_path, foreign)
    assert _sweep(store, [foreign], _ctx(), _Sent()).withdrawn == []
    mine = _proposal(_plan(_feature()), sprint=6)
    store.save(mine)
    assert _sweep(store, [mine], _ctx(knowledge_on=False), _Sent()).withdrawn == []


def test_a_same_tenant_decision_for_another_project_is_left_alone(tmp_path: Path) -> None:
    wrong = _proposal(_plan(_feature()))
    wrong.project = "wrong-project-same-tenant"
    store = _saved(tmp_path, wrong)
    assert _sweep(store, [wrong], _ctx(), _Sent()).withdrawn == []
    assert store.get(wrong.id).status is DecisionStatus.PENDING  # type: ignore[union-attr]


def test_the_store_refuses_a_close_outside_the_checked_scope(tmp_path: Path) -> None:
    d = _proposal(_plan(_feature()))
    store = _saved(tmp_path, d)
    plan = d.structured_plan.model_dump(mode="json")  # type: ignore[union-attr]
    assert store.expire_pending(d.id, "x", expect_plan=plan, expect_scope=(TENANT, "other")) is None
    assert (
        store.expire_pending(d.id, "x", expect_plan=plan, expect_scope=("t2", "ts-tally")) is None
    )
    assert store.expire_pending(d.id, "x", expect_plan=plan, expect_scope=(TENANT, "ts-tally"))


def test_mixed_work_is_never_auto_closed(tmp_path: Path) -> None:
    valid = PlanItem(
        title="Add a README example",
        files=["README.md"],
        checks=[WorkCheck(kind="file_contains", arg="README.md", text="formatMoney(-5)")],
    )
    d = _proposal(_plan(_feature(), valid))
    store = _saved(tmp_path, d)
    sent = _Sent()
    assert revalidation_reasons(d, _ctx()) == []
    assert _sweep(store, [d], _ctx(), sent).withdrawn == [] and sent.mail == []
    assert store.get(d.id).status is DecisionStatus.PENDING  # type: ignore[union-attr]


def test_an_owner_approval_during_the_read_stands(tmp_path: Path) -> None:
    d = _proposal(_plan(_feature()))
    store = _saved(tmp_path, d)

    def context_for(_d: Decision) -> ProposalContext:
        store.update_status(d.id, DecisionStatus.APPROVED, "owner")
        return _ctx()

    sent = _Sent()
    result = run_proposal_lifecycle(
        [d], context_for=context_for, store=store, notify=sent.notify, record=sent.record, now=NOW
    )
    assert result.withdrawn == [] and sent.mail == []
    assert store.get(d.id).status is DecisionStatus.APPROVED  # type: ignore[union-attr]


def test_a_plan_changed_during_the_read_is_not_withdrawn(tmp_path: Path) -> None:
    d = _proposal(_plan(_feature()))
    store = _saved(tmp_path, d)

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
    assert store.get(d.id).status is DecisionStatus.PENDING  # type: ignore[union-attr]


def test_without_a_proof_the_proposal_is_left_byte_identical(tmp_path: Path) -> None:
    d = _proposal(_plan(_feature()))
    store = _saved(tmp_path, d)
    before = (tmp_path / "d.json").read_bytes()
    _sweep(store, [d], _ctx(evidence=None), _Sent())
    assert (tmp_path / "d.json").read_bytes() == before


def test_the_proof_is_computed_once_per_decision(tmp_path: Path) -> None:
    reads: list[str] = []

    class _Counting(dict[str, str]):
        def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
            reads.append(key)
            return super().get(key, default)

    files = _Counting(TREE)
    d = _proposal(_plan(_feature()))
    store = _saved(tmp_path, d)
    ctx = _ctx(pinned=_tree(files))
    reads.clear()
    proven_duplicates(d.structured_plan, ctx.pinned, ctx.evidence)
    once = len(reads)
    reads.clear()
    _sweep(store, [d], ctx, _Sent())
    assert len(reads) == once > 0


def test_a_minted_decision_records_the_baseline_it_read() -> None:
    from minions.scheduled.weekly_planning import _knowledge_record_stamp

    assert _knowledge_record_stamp(_plan(_feature())) == {
        "knowledge_baseline_id": "b-1",
        "knowledge_generation": 1,
    }
    off = StructuredSprintPlan(goal="g", knowledge={"enabled": False})
    assert _knowledge_record_stamp(off) == {}
    assert _knowledge_record_stamp(None) == {}
