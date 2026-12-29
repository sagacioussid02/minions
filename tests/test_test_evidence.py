"""Test-evidence fix (Dec 28): PR-time checks get real head evidence.

Layer 1 is the pure evidence object (``crews/test_evidence.py``): a
named test passes only from its own scoped-run record, or from a green
full-suite execution at the head plus the name being a real test-case
definition in the final tree. Layer 2 is the engineer wiring
(``_capture_head_test_evidence`` + ``_reevaluate_work_order_checks``):
after preflight, the order's checks are re-evaluated against the final
file set with that evidence — the evaluation the sprint floor reads at
close. Before this fix the only evaluation was the claim gate's,
which runs before preflight and can never see test evidence, so every
test-carrying order recorded unknown and could not count at close
(go-tally Sprint 5 closed 0/2 with both PRs merged in-window).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minions.crews.base_test_check import BaseRun
from minions.crews.engineer import (
    FilePatch,
    _capture_head_test_evidence,
    _reevaluate_work_order_checks,
)
from minions.crews.test_evidence import HeadTestEvidence
from minions.crews.work_order_checks import evaluate_work_order_checks
from minions.models.decision import Decision, DecisionType
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import WorkCheck

REPO_ROOT = Path(__file__).resolve().parents[1]

BASE_TREE = {
    "tally.go": "package tally\n\nfunc SplitEqually() {}\n",
    "tally_test.go": "package tally\n\nfunc TestSplitEqually() {}\n",
}

PATCHES = [
    FilePatch(
        path="format_money.go",
        operation="create",
        content='package tally\n\nfunc FormatMoney(cents int) string { return "" }\n',
    ),
    FilePatch(
        path="format_money_test.go",
        operation="create",
        content="package tally\n\nfunc TestFormatMoney() {}\n",
    ),
]

CHECKS = [
    WorkCheck(kind="exports", arg="FormatMoney"),
    WorkCheck(kind="test_passes", arg="TestFormatMoney"),
    WorkCheck(kind="base_tests_pass"),
]


class _GitHub:
    """The after-merge fake: main holds the base tree only."""

    def __init__(self, tree: dict[str, str] | None = None) -> None:
        self._tree = BASE_TREE if tree is None else tree

    def list_files(self, *, branch: str) -> list[str]:
        return sorted(self._tree)

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self._tree.get(path)


def _decision() -> Decision:
    return Decision(
        project="Demo", type=DecisionType.FEATURE, summary="x", rationale="y",
        proposer_role="manager", proposer_agent_id="manager@Demo",
    )  # fmt: skip


def _manifest():
    return load_manifest(REPO_ROOT / "projects" / "demo.yaml")


def _statuses(results) -> list[str]:
    return [r.status for r in results] if results is not None else []


def _capture(*, github=None, preflight_state=None, run_head_tests=None, patches=None):
    if preflight_state is not None:
        # Repair A round 2: these fixtures model a clean pinned checkout.
        preflight_state = {"tested_tree_clean": True, **preflight_state}
    return _capture_head_test_evidence(
        manifest=_manifest(),
        decision=_decision(),
        github=github or _GitHub(),  # type: ignore[arg-type]
        allowed_files=PATCHES if patches is None else patches,
        read_branch="main",
        target_branch=None,
        preflight_state=preflight_state
        if preflight_state is not None
        else {
            "tested_sha": "basesha",
            "tested_tree_clean": True,
            "steps": [{"step": "test", "command": "go test ./...", "ok": True}],
        },
        run_head_tests=run_head_tests,
    )


def _reevaluate(evidence, *, github=None, patches=None):
    return _reevaluate_work_order_checks(
        github=github or _GitHub(),  # type: ignore[arg-type]
        files=PATCHES if patches is None else patches,
        branch="main",
        checks=CHECKS,
        evidence=evidence,
    )


# ---- layer 1: the evidence object's verdicts -------------------------------


def test_scoped_run_verdicts_are_direct() -> None:
    ev = HeadTestEvidence(
        tested_sha="abc123",
        tree_digest="tree1",
        suite_passed=None,
        passed=frozenset({"TestA"}),
        failed=frozenset({"TestB"}),
        errored=frozenset({"TestC"}),
    )
    assert ev.test_passed("TestA") is True
    assert ev.test_passed("TestB") is False
    # Errored = the file could not execute: no verdict for the test.
    assert ev.test_passed("TestC") is None
    assert ev.test_passed("TestNeverSeen") is None
    assert ev.base_tests_passed() is None


def test_green_suite_plus_real_definition_passes() -> None:
    # Dot #747 point 1: a definition + a green suite is NOT a pass for
    # the named test — only an execution receipt is. The base verdict
    # needs the full step's own receipts coverage, not a definition.
    ev = HeadTestEvidence(
        tested_sha="abc123",
        tree_digest="tree1",
        suite_passed=True,
        defined=frozenset({"TestFormatMoney"}),
        base_coverage_complete=True,
    )
    assert ev.test_passed("TestFormatMoney") is None
    assert ev.base_tests_passed() is True
    ev2 = HeadTestEvidence(
        tested_sha="abc123",
        tree_digest="tree1",
        suite_passed=True,
        passed=frozenset({"TestFormatMoney"}),
        base_coverage_complete=True,
    )
    assert ev2.test_passed("TestFormatMoney") is True


def test_green_suite_alone_never_passes_a_named_test() -> None:
    # The MainTestEvidence trap: suite green + the name merely
    # mentioned somewhere must NOT pass. Without a definition (and
    # without a scoped record) the verdict is no record.
    ev = HeadTestEvidence(suite_passed=True, defined=frozenset())
    assert ev.test_passed("TestFormatMoney") is None


def test_no_suite_record_means_no_fallback() -> None:
    ev = HeadTestEvidence(suite_passed=None, defined=frozenset({"TestFormatMoney"}))
    assert ev.test_passed("TestFormatMoney") is None
    assert ev.base_tests_passed() is None


def test_failed_suite_is_a_failed_base_and_no_fallback() -> None:
    ev = HeadTestEvidence(
        tested_sha="abc123",
        tree_digest="tree1",
        suite_passed=False,
        defined=frozenset({"TestFormatMoney"}),
    )
    assert ev.base_tests_passed() is False
    assert ev.test_passed("TestFormatMoney") is None


# ---- layer 2: capture + re-evaluation --------------------------------------


def test_without_evidence_the_claim_gate_evaluation_stays_unknown() -> None:
    # The pre-fix state of the world: same checks, same tree, no
    # evidence provider — the test checks can only read unknown.
    read_file = lambda path: {**BASE_TREE, **{p.path: p.content for p in PATCHES}}.get(path)  # noqa: E731
    files = [*BASE_TREE, *(p.path for p in PATCHES)]
    results = evaluate_work_order_checks(CHECKS, read_file=read_file, files=files)
    assert _statuses(results) == ["pass", "unknown", "unknown"]


def test_reevaluation_with_scoped_evidence_counts_the_order() -> None:
    ev = _capture(run_head_tests=lambda: BaseRun(passed=["TestFormatMoney"]))
    results = _reevaluate(ev)
    # exports + the named test pass from their receipts; the base
    # verdict stays unknown — a scoped run never proves the full suite.
    assert _statuses(results) == ["pass", "pass", "unknown"]
    assert ev.tested_sha == "basesha"


def test_reevaluation_uses_preflight_step_receipts() -> None:
    # The ACTUAL final-preflight test step's receipts (attached by the
    # preflight runner) decide both test checks — including
    # TestSplitEqually, defined in an unchanged file the scoped run
    # would not have covered. No scoped run is needed or made.
    ev = _capture(
        preflight_state={
            "tested_sha": "basesha",
            # Repair A round 2: full-suite proof is the BASE run's own
            # receipts (its inventory), all executed again on the head.
            "test_receipts_base": {
                "passed": ["TestSplitEqually"],
                "failed": [],
                "skipped": [],
                "errored": [],
            },
            "steps": [
                {
                    "step": "test",
                    "command": "go test ./...",
                    "ok": True,
                    "test_receipts": {
                        "passed": ["TestFormatMoney", "TestSplitEqually"],
                        "failed": [],
                        "skipped": [],
                        "errored": [],
                        "passed_ids": ["TestFormatMoney", "TestSplitEqually"],
                        "failed_ids": [],
                        "skipped_ids": [],
                        "errored_ids": [],
                    },
                }
            ],
        },
        run_head_tests=lambda: None,
    )
    checks = [
        WorkCheck(kind="test_passes", arg="TestFormatMoney"),
        WorkCheck(kind="test_passes", arg="TestSplitEqually"),
        WorkCheck(kind="base_tests_pass"),
    ]
    results = _reevaluate_work_order_checks(
        github=_GitHub(),  # type: ignore[arg-type]
        files=PATCHES,
        branch="main",
        checks=checks,
        evidence=ev,
    )
    assert _statuses(results) == ["pass", "pass", "pass"]


def test_reevaluation_without_receipts_stays_unknown() -> None:
    # Green suite flag alone, no receipts: nothing is decided.
    ev = _capture(run_head_tests=lambda: None)
    results = _reevaluate(ev)
    assert _statuses(results) == ["pass", "unknown", "unknown"]


def test_scoped_failure_is_recorded_as_a_fail() -> None:
    ev = _capture(run_head_tests=lambda: BaseRun(failed_assertion=["TestFormatMoney"]))
    results = _reevaluate(ev)
    assert _statuses(results) == ["pass", "fail", "unknown"]


def test_no_test_step_ran_keeps_test_checks_unknown() -> None:
    ev = _capture(
        preflight_state={"tested_sha": "basesha", "steps": []},
        run_head_tests=lambda: None,
    )
    assert ev.suite_passed is None
    results = _reevaluate(ev)
    assert _statuses(results) == ["pass", "unknown", "unknown"]


def test_comment_mention_is_not_a_definition() -> None:
    # Dot's replay trap, at the capture layer: the name appears in a
    # test file's comment text but no test defines it, so even with a
    # green suite the check stays unknown — never a pass.
    patches = [
        FilePatch(
            path="notes_test.go",
            operation="create",
            content="package tally\n\n// TestGhost will cover this later.\n",
        )
    ]
    ev = _capture(run_head_tests=lambda: None, patches=patches)
    assert "TestGhost" not in ev.defined
    results = _reevaluate_work_order_checks(
        github=_GitHub(),  # type: ignore[arg-type]
        files=patches,
        branch="main",
        checks=[WorkCheck(kind="test_passes", arg="TestGhost")],
        evidence=ev,
    )
    assert _statuses(results) == ["unknown"]


def test_reevaluation_uses_the_final_files_not_the_original_ones() -> None:
    # Preflight corrections replace the file set: a symbol the original
    # patch lacked but the corrected patch adds must pass — the
    # recorded evaluation binds to the final tree (Dot point 1).
    corrected = [
        FilePatch(
            path="format_money.go",
            operation="create",
            content='package tally\n\nfunc FormatMoney(cents int) string { return "" }\n',
        )
    ]
    ev = _capture(run_head_tests=lambda: None, patches=corrected)
    results = _reevaluate(ev, patches=corrected)
    assert _statuses(results)[0] == "pass"


def test_capture_never_raises_on_a_broken_github() -> None:
    class _Broken:
        def list_files(self, *, branch: str) -> list[str]:
            raise RuntimeError("boom")

        def get_text_file(self, *, path: str, branch: str) -> str | None:
            raise RuntimeError("boom")

    ev = _capture(github=_Broken(), run_head_tests=lambda: None)
    assert ev.defined == frozenset()
    assert _reevaluate(ev, github=_Broken()) is None


def test_evidence_binds_to_the_preflight_head() -> None:
    ev = _capture(
        preflight_state={
            "tested_sha": "deadbeef",
            "steps": [{"step": "test", "command": "go test ./...", "ok": False}],
        },
        run_head_tests=lambda: None,
    )
    assert ev.tested_sha == "deadbeef"
    assert ev.suite_passed is False
    results = _reevaluate(ev)
    # The suite failed at this head: base_tests_pass records the fail
    # (in production the run stops at the preflight gate before this
    # evidence is ever used — the object itself stays honest).
    assert _statuses(results) == ["pass", "unknown", "fail"]


def test_any_evidence_object_with_the_protocol_works() -> None:
    # The re-evaluation only relies on the TestEvidence protocol.
    class _Stub:
        # Repair A round 2: an evidence object must name the SHA it is
        # pinned to; without one nothing is read.
        tested_sha = "basesha"
        tree_digest = None

        def test_passed(self, name: str) -> bool | None:
            return True

        def base_tests_passed(self) -> bool | None:
            return True

    results = _reevaluate(_Stub())
    assert _statuses(results) == ["pass", "pass", "pass"]


_ = Any  # typing anchor for future fakes
