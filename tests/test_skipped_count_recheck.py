"""pr-claims-verification task 6 (D6): skipped-count delta in the merge recheck.

Three layers:

* the pure counts step (``crews/suite_counts.skipped_count_failure``):
  both counts present, SHA-matched and an unjustified skipped increase
  fails naming both counts; justified / equal / lower / missing /
  SHA-mismatched are all no-ops;
* the handoff: a recheck built from that step (exactly as
  ``__main__._recheck`` builds it) makes ``merge_and_tell`` hand the
  PR to the owner, while a missing-counts recheck merges exactly as
  before (``__main__._recheck`` itself is a closure inside the worker
  builder, so the step is exercised at this seam and its wiring into
  ``_recheck`` is asserted on the source);
* the record: ``tested_sha`` round-trips from the engineer result to
  the persisted run record the recheck reads.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from minions.autonomy.act import merge_and_tell
from minions.autonomy.gates import GateInputs, Verdict, evaluate
from minions.autonomy.merge_slot import MergeSlotStore
from minions.crews.assertion_guard import may_change_tests
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.crews.suite_counts import SuiteCounts, skipped_count_failure
from minions.github.models import PullRequest

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
SHA = "abc123"
BASE = SuiteCounts(passed=40, failed=1, skipped=3, total=44)
HEAD_ROSE = SuiteCounts(passed=38, failed=1, skipped=5, total=44)
HEAD_SAME = SuiteCounts(passed=40, failed=1, skipped=3, total=44)
HEAD_FELL = SuiteCounts(passed=41, failed=1, skipped=2, total=44)

# ---- the pure counts step -------------------------------------------------------


def test_increase_fails_naming_both_counts() -> None:
    failure = skipped_count_failure(
        BASE, HEAD_ROSE, tested_sha=SHA, merging_sha=SHA, justified=False
    )
    assert failure is not None
    assert "3 (base)" in failure and "5 (head)" in failure
    assert failure == (
        "suite skipped count rose from 3 (base) to 5 (head); "
        "the work order did not ask for tests to be skipped"
    )


def test_justified_increase_is_a_no_op() -> None:
    # The evidence may_change_tests accepts: the task asked for it.
    assert may_change_tests("Please update the tests to skip the flaky ones")
    assert (
        skipped_count_failure(BASE, HEAD_ROSE, tested_sha=SHA, merging_sha=SHA, justified=True)
        is None
    )


def test_equal_or_lower_skipped_is_a_no_op() -> None:
    for head in (HEAD_SAME, HEAD_FELL):
        assert (
            skipped_count_failure(BASE, head, tested_sha=SHA, merging_sha=SHA, justified=False)
            is None
        )


def test_missing_counts_are_a_no_op() -> None:
    for base, head in ((None, HEAD_ROSE), (BASE, None), (None, None)):
        assert (
            skipped_count_failure(base, head, tested_sha=SHA, merging_sha=SHA, justified=False)
            is None
        )


def test_sha_mismatch_makes_counts_missing() -> None:
    # Counts measured on another head are not trusted for this merge.
    assert (
        skipped_count_failure(
            BASE, HEAD_ROSE, tested_sha="someone-elses-head", merging_sha=SHA, justified=False
        )
        is None
    )
    # No tested SHA recorded at all (older runs) is likewise a no-op.
    assert (
        skipped_count_failure(BASE, HEAD_ROSE, tested_sha=None, merging_sha=SHA, justified=False)
        is None
    )


def test_total_drop_alone_is_not_a_failure() -> None:
    # D6 defines no total rule: total is recorded for future use only,
    # so a dropped total with an unchanged skipped count merges.
    head = SuiteCounts(passed=30, failed=1, skipped=3, total=34)
    assert (
        skipped_count_failure(BASE, head, tested_sha=SHA, merging_sha=SHA, justified=False) is None
    )


# ---- the handoff through merge_and_tell ------------------------------------------


def _verdict() -> Verdict:
    return evaluate(
        GateInputs(
            mode="on", planner_risk="low", files=[], head_sha=SHA,
            reviewed_head_sha=SHA, reviewers_approved=True, ci_conclusion="success",
            labels=[], owner_must_merge=False, budget_ok=True, scope_mismatch=False,
            consent="active", notifier_verified=True, merges_today=0, notify_failed=False,
        )
    )  # fmt: skip


def _rec(**kw: Any) -> EngineerRunRecord:
    base: dict[str, Any] = {
        "decision_id": "d1",
        "project": "Demo",
        "completed_at": NOW,
        "pr_url": "https://github.com/x/Demo/pull/7",
        "pr_number": 7,
        "pr_state": "open",
        "review_status": "crew_approved",
        "reviewed_head_sha": SHA,
    }
    base.update(kw)
    return EngineerRunRecord(**base)


def _pr() -> PullRequest:
    return PullRequest(
        number=7, title="t", state="open", head="b", head_sha=SHA,
        base="main", draft=False, html_url="u", labels=[],
    )  # fmt: skip


class _GH:
    def __init__(self) -> None:
        self.merge_calls: list[dict[str, Any]] = []

    def merge_pull_request(self, **kw: Any) -> bool:
        self.merge_calls.append(kw)
        return True


def _counts_recheck(rec: EngineerRunRecord, evidence: list[str]):
    """The counts step as __main__._recheck composes it (helper + evidence)."""

    def check() -> tuple[bool, str | None]:
        failure = skipped_count_failure(
            rec.suite_counts_base,
            rec.suite_counts_head,
            tested_sha=rec.tested_sha,
            merging_sha=SHA,
            justified=may_change_tests(*evidence),
        )
        return (failure is None), failure

    return check


def _merge(tmp_path: Path, rec: EngineerRunRecord, evidence: list[str]) -> tuple[str, _GH]:
    gh = _GH()
    out = merge_and_tell(
        tenant_id="t1",
        rec=rec,
        pr=_pr(),
        verdict=_verdict(),
        github=gh,
        record_activity=lambda _e: None,
        notify=lambda _s, _b: None,
        set_notify_failed=lambda _f: None,
        reservation_store=MergeSlotStore(tmp_path / "slots.json"),
        daily_cap=10,
        recheck=_counts_recheck(rec, evidence),
        now=lambda: NOW,
    )
    return out, gh


def test_increase_hands_the_pr_to_the_owner(tmp_path: Path) -> None:
    rec = _rec(suite_counts_base=BASE, suite_counts_head=HEAD_ROSE, tested_sha=SHA)
    out, gh = _merge(tmp_path, rec, evidence=["Add the widget"])
    assert out == "handed_to_owner"
    assert gh.merge_calls == []
    assert rec.owner_must_merge is True
    assert "3 (base)" in (rec.merge_blocked_reason or "")
    assert "5 (head)" in (rec.merge_blocked_reason or "")


def test_justified_increase_merges(tmp_path: Path) -> None:
    rec = _rec(suite_counts_base=BASE, suite_counts_head=HEAD_ROSE, tested_sha=SHA)
    out, gh = _merge(tmp_path, rec, evidence=["Update the tests: two are outdated"])
    assert out == "merged"
    assert len(gh.merge_calls) == 1


def test_missing_counts_merge_exactly_as_before(tmp_path: Path) -> None:
    rec = _rec()
    out, gh = _merge(tmp_path, rec, evidence=[])
    assert out == "merged"
    assert len(gh.merge_calls) == 1
    assert rec.merge_blocked_reason is None


def test_sha_mismatch_merges_as_a_no_op(tmp_path: Path) -> None:
    rec = _rec(suite_counts_base=BASE, suite_counts_head=HEAD_ROSE, tested_sha="older-head")
    out, gh = _merge(tmp_path, rec, evidence=["Add the widget"])
    assert out == "merged"
    assert len(gh.merge_calls) == 1


# ---- the record -------------------------------------------------------------------


def test_tested_sha_round_trips_to_the_record(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    result = EngineerResult(
        decision_id="d1", suite_counts_base=BASE, suite_counts_head=HEAD_ROSE, tested_sha=SHA
    )
    record = store.save(result, project="Demo")
    assert record.tested_sha == SHA
    loaded = store.get("d1")
    assert loaded is not None and loaded.tested_sha == SHA


def test_result_without_a_tested_sha_stays_unrecorded(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    record = store.save(EngineerResult(decision_id="d2"), project="Demo")
    assert record.tested_sha is None


def test_main_recheck_wires_the_counts_step() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "minions" / "__main__.py").read_text()
    recheck = source[source.index("def _recheck") : source.index("def _act")]
    assert "skipped_count_failure" in recheck
    assert "may_change_tests" in recheck
    assert "_counts_evidence" in source
