"""Repair A (#747 evidence and identity): one fail-first test per case Dot
reproduced on Dec 28, plus the positive cases that must keep working.

Every case here passed (wrongly) on main before this repair.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from minions.crews import engineer
from minions.crews.engineer import (
    _capture_head_test_evidence,
    _reevaluate_work_order_checks,
    _test_command_filtered,
)
from minions.crews.test_evidence import order_revision
from minions.models.sprint_plan import WorkCheck
from minions.scheduled.post_deploy_verify import MainTestEvidence
from minions.sprint_audit.floor import work_order_checks_pass
from tests.test_test_evidence import PATCHES, _decision, _manifest
from tests.test_test_evidence_dot_review import (
    MERGE_SHA,
    _run,
    _SweepGH,
    _task,
)
from tests.test_test_evidence_dot_review import _manifest as _sweep_manifest
from tests.test_test_evidence_dot_review import _sweep as _dot_sweep

# ---- 1. main-test evidence semantics ---------------------------------------


def _main(runs: list[dict[str, Any]], receipts: dict[str, str] | None = None) -> MainTestEvidence:
    return MainTestEvidence(runs, read_file=lambda _p: None, files=[], test_receipts=receipts)


def test_green_python_suite_beside_skipped_go_suite_is_not_a_full_pass() -> None:
    ev = _main(
        [
            {"name": "tests python", "status": "completed", "conclusion": "success"},
            {"name": "tests go", "status": "completed", "conclusion": "skipped"},
        ]
    )
    assert ev.base_tests_passed() is None


def test_every_suite_green_is_a_full_pass() -> None:
    ev = _main(
        [
            {"name": "tests python", "status": "completed", "conclusion": "success"},
            {"name": "tests go", "status": "completed", "conclusion": "success"},
        ]
    )
    assert ev.base_tests_passed() is True


def test_failed_generic_suite_does_not_fail_an_unobserved_named_test() -> None:
    ev = _main([{"name": "tests", "status": "completed", "conclusion": "failure"}])
    assert ev.base_tests_passed() is False
    assert ev.test_passed("test_never_collected") is None


def test_skipped_receipt_is_unknown_not_failed() -> None:
    ev = _main(
        [{"name": "tests", "status": "completed", "conclusion": "success"}],
        receipts={"test_a": "skipped", "test_b": "failed", "test_c": "passed"},
    )
    assert ev.test_passed("test_a") is None
    assert ev.test_passed("test_b") is False
    assert ev.test_passed("test_c") is True


def test_suite_name_substring_or_check_title_is_not_named_proof() -> None:
    ev = _main(
        [
            {"name": "tests", "status": "completed", "conclusion": "success"},
            {"name": "test_format_money", "status": "completed", "conclusion": "success"},
            {"name": "ci::test_format_money", "status": "completed", "conclusion": "success"},
        ]
    )
    assert ev.test_passed("test_format_money") is None


# ---- 2. head-test capture: filtered and skipped-only runs ------------------


@pytest.mark.parametrize(
    ("command", "filtered"),
    [
        ("pytest tests/test_only_one.py", True),
        ("pytest tests/test_x.py::test_a", True),
        ("python -m pytest tests/test_a.py", True),
        ("npx vitest run src/a.test.ts", True),
        ("pytest -q", False),
        ("python -m pytest", False),
        ("python manage.py test", False),
        ("go test ./...", False),
        ("npm test", False),
    ],
)
def test_path_selection_is_a_filtered_command(command: str, filtered: bool) -> None:
    assert _test_command_filtered(command) is filtered


def _receipts(passed: list[str], skipped: list[str] | None = None) -> dict[str, Any]:
    skipped = skipped or []
    return {
        "passed": passed,
        "failed": [],
        "skipped": skipped,
        "errored": [],
        "passed_ids": passed,
        "failed_ids": [],
        "skipped_ids": skipped,
        "errored_ids": [],
    }


def _capture(command: str, receipts: dict[str, Any], total: int | None) -> Any:
    state: dict[str, Any] = {
        "tested_sha": "basesha",
        "steps": [{"step": "test", "command": command, "ok": True, "test_receipts": receipts}],
    }
    if total is not None:
        state["suite_counts_head"] = SimpleNamespace(total=total)
    from tests.test_test_evidence import _GitHub

    return _capture_head_test_evidence(
        manifest=_manifest(),
        decision=_decision(),
        github=_GitHub(),  # type: ignore[arg-type]
        allowed_files=PATCHES,
        read_branch="main",
        target_branch=None,
        preflight_state=state,
        run_head_tests=lambda: None,
    )


def test_one_file_selection_is_not_base_coverage() -> None:
    ev = _capture("pytest tests/test_only_one.py", _receipts(["test_a"]), total=1)
    assert ev.base_coverage_complete is False
    assert ev.base_tests_passed() is None


def test_skipped_only_run_is_not_base_coverage() -> None:
    ev = _capture("go test ./...", _receipts([], skipped=["TestA", "TestB"]), total=2)
    assert ev.base_coverage_complete is False
    assert ev.base_tests_passed() is None


def test_unknown_inventory_is_not_base_coverage() -> None:
    ev = _capture("go test ./...", _receipts(["TestA"]), total=None)
    assert ev.base_coverage_complete is False


def test_complete_unfiltered_suite_is_base_coverage() -> None:
    ev = _capture("go test ./...", _receipts(["TestA", "TestB"]), total=2)
    assert ev.base_coverage_complete is True
    assert ev.base_tests_passed() is True


# ---- 3. pinned head-test runner and re-evaluation ---------------------------


def _runner(monkeypatch: pytest.MonkeyPatch, *, pin: str | None, head: str) -> Any:
    seen: dict[str, Any] = {}

    def fake_resolve(_manifest: Any, *, cache_dir: Any, ref: str | None) -> str:
        seen["ref"] = ref
        return "/tmp/fake-clone"

    monkeypatch.setattr("minions.working_tree.resolve_working_tree", fake_resolve)
    monkeypatch.setattr(engineer, "_checkout_is", lambda _root, sha: sha == head)
    runner = engineer._make_head_test_runner(
        manifest=_manifest(),
        decision=_decision(),
        allowed_files=PATCHES,
        target_branch="main",
        pin_sha=pin,
    )
    return runner, seen


def test_head_runner_without_a_pinned_sha_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, seen = _runner(monkeypatch, pin=None, head="abc")
    assert runner is None or runner() is None
    assert seen.get("ref") is None


def test_head_runner_on_a_moved_checkout_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, seen = _runner(monkeypatch, pin="testedsha", head="movedsha")
    if runner is not None:
        assert runner() is None
        assert seen["ref"] == "testedsha"


class _RecordingGitHub:
    def __init__(self) -> None:
        self.refs: list[str] = []

    def list_files(self, *, branch: str) -> list[str]:
        self.refs.append(branch)
        return ["tally.go"]

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        self.refs.append(branch)
        return "package tally\n"


def test_reevaluation_reads_the_tested_sha_not_the_moving_branch() -> None:
    gh = _RecordingGitHub()
    ev = SimpleNamespace(tested_sha="testedsha", tree_digest=None)
    _reevaluate_work_order_checks(
        github=gh,  # type: ignore[arg-type]
        files=PATCHES,
        branch="main",
        checks=[WorkCheck(kind="exports", arg="FormatMoney")],
        evidence=ev,
    )
    assert gh.refs
    assert set(gh.refs) == {"testedsha"}


# ---- 4. post-merge sweep identity binding -----------------------------------


def _sweep(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, run: Any, task: Any, gh: Any) -> Any:
    return _dot_sweep(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests={"demo": _sweep_manifest()},
        runs=[run],
        tasks=[task],
        opener=lambda _m: gh,
    )


def _gh() -> _SweepGH:
    return _SweepGH(trees={MERGE_SHA: {"src/money.py": "def format_money():\n    pass\n"}})


EXPORTS = [{"kind": "exports", "arg": "format_money"}]


@pytest.fixture
def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions import activity

    monkeypatch.setattr(activity, "append", lambda _e: None)


def test_url_naming_another_pr_is_not_stamped(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task, pr_url="https://github.com/o/demo/pull/99")  # run.pr_number is 7
    report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key is None
    assert report.work_order_outcomes[0].status == "pending"


def test_task_of_another_decision_is_not_stamped(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task).model_copy(update={"decision_id": "another-decision"})
    _report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key is None


def test_run_without_a_pr_url_is_not_stamped(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task, pr_url=None)
    _report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key is None


def test_client_that_names_no_repo_is_not_stamped(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task)
    gh = _gh()
    gh.repo = None  # type: ignore[assignment]
    _report, store = _sweep(tmp_path, monkeypatch, run, task, gh)
    assert store.runs[run.decision_id].work_order_checked_key is None


def test_merged_head_other_than_reviewed_head_is_not_stamped(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task).model_copy(update={"reviewed_head_sha": "b" * 40})
    _report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key is None


def test_matching_identity_is_stamped_with_the_order_revision(
    tmp_path, monkeypatch, _quiet
) -> None:
    task = _task(EXPORTS)
    run = _run(task)
    _report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    key = store.runs[run.decision_id].work_order_checked_key or ""
    rev = order_revision(EXPORTS, None)
    assert key == f"{MERGE_SHA}:{rev}:pass"


def test_a_key_for_another_order_revision_is_not_final(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    stale = f"{MERGE_SHA}:{order_revision([{'kind': 'exports', 'arg': 'other'}], None)}:pass"
    run = _run(task).model_copy(update={"work_order_checked_key": stale})
    _report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key == (
        f"{MERGE_SHA}:{order_revision(EXPORTS, None)}:pass"
    )


def test_a_legacy_two_part_key_stays_final(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task).model_copy(update={"work_order_checked_key": f"{MERGE_SHA}:pass"})
    report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key == f"{MERGE_SHA}:pass"
    assert report.work_order_outcomes[0].reason == "already evaluated for this merge"


# ---- 5. sprint floor binding ------------------------------------------------

FLOOR_CHECKS = [{"kind": "exports", "arg": "f"}, {"kind": "test_passes", "arg": "test_f"}]


def _floor(lines: list[str], tested_sha: str | None = "sha1") -> bool | None:
    task = SimpleNamespace(payload={"work_order": {"checks": FLOOR_CHECKS}})
    run = SimpleNamespace(work_order_check_results=lines, tested_sha=tested_sha)
    return work_order_checks_pass(task, run)  # type: ignore[arg-type]


def _line(status: str, stamp: str = "") -> str:
    return f"test_passes test_f: {status} — receipt {stamp}".rstrip()


EXPORT_PASS = "exports f: pass — defined"


def test_floor_does_not_credit_an_unbound_test_pass() -> None:
    assert _floor([EXPORT_PASS, _line("pass")]) is False


def test_floor_credits_a_test_pass_bound_to_this_order() -> None:
    rev = order_revision(FLOOR_CHECKS, "tree1")
    stamp = f"[evidence tested_sha=sha1 tree=tree1 rev={rev}]"
    assert _floor([EXPORT_PASS, _line("pass", stamp)]) is True


def test_floor_does_not_credit_a_pass_for_another_order_revision() -> None:
    rev = order_revision([{"kind": "test_passes", "arg": "other"}], "tree1")
    stamp = f"[evidence tested_sha=sha1 tree=tree1 rev={rev}]"
    assert _floor([EXPORT_PASS, _line("pass", stamp)]) is False


def test_floor_does_not_credit_a_pass_for_another_tested_sha() -> None:
    rev = order_revision(FLOOR_CHECKS, "tree1")
    stamp = f"[evidence tested_sha=sha2 tree=tree1 rev={rev}]"
    assert _floor([EXPORT_PASS, _line("pass", stamp)]) is False


def test_floor_does_not_credit_a_pass_without_a_tree() -> None:
    rev = order_revision(FLOOR_CHECKS, None)
    stamp = f"[evidence tested_sha=sha1 tree=none rev={rev}]"
    assert _floor([EXPORT_PASS, _line("pass", stamp)]) is False


def test_dict_and_workcheck_revisions_agree() -> None:
    as_models = [WorkCheck(kind="exports", arg="f"), WorkCheck(kind="base_tests_pass")]
    as_dicts = [{"kind": "exports", "arg": "f"}, {"kind": "base_tests_pass"}]
    assert order_revision(as_models, "t") == order_revision(as_dicts, "t")
