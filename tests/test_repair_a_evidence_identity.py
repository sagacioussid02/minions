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


def test_every_required_suite_green_is_a_full_pass() -> None:
    runs = [
        {"name": "tests python", "status": "completed", "conclusion": "success"},
        {"name": "tests go", "status": "completed", "conclusion": "success"},
    ]
    ev = MainTestEvidence(runs, required_suites=["tests python", "tests go"])
    assert ev.base_tests_passed() is True


def test_green_ci_without_a_suite_inventory_is_unknown() -> None:
    # Round 2 (Dot): generic green CI is not proof of suite execution.
    ev = _main([{"name": "tests", "status": "completed", "conclusion": "success"}])
    assert ev.base_tests_passed() is None


def test_a_missing_required_suite_is_unknown() -> None:
    ev = MainTestEvidence(
        [{"name": "tests python", "status": "completed", "conclusion": "success"}],
        required_suites=["tests python", "tests go"],
    )
    assert ev.base_tests_passed() is None


def test_a_name_that_merely_contains_test_is_not_a_suite() -> None:
    ev = MainTestEvidence(
        [{"name": "lint test config", "status": "completed", "conclusion": "success"}],
    )
    assert ev.has_record is False
    assert ev.base_tests_passed() is None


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


def _capture(
    command: str,
    receipts: dict[str, Any],
    total: int | None,
    *,
    base: dict[str, Any] | None = None,
    clean: bool = True,
) -> Any:
    state: dict[str, Any] = {
        "tested_sha": "basesha",
        "tested_tree_clean": clean,
        "test_receipts_base": base,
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


def test_counts_alone_never_prove_coverage() -> None:
    # Round 2 (Dot): the step's own total is circular.
    ev = _capture("pytest tests/unit", _receipts(["test_a"]), total=1)
    assert ev.base_coverage_complete is False


def test_head_missing_a_base_test_is_not_coverage() -> None:
    ev = _capture(
        "go test ./...", _receipts(["TestA"]), total=1, base=_receipts(["TestA", "TestB"])
    )
    assert ev.base_coverage_complete is False


def test_head_skipping_a_test_the_base_executed_is_not_coverage() -> None:
    ev = _capture(
        "go test ./...",
        _receipts(["TestA"], skipped=["TestB"]),
        total=2,
        base=_receipts(["TestA", "TestB"]),
    )
    assert ev.base_coverage_complete is False


def test_a_skip_the_base_also_had_is_allowed() -> None:
    ev = _capture(
        "go test ./...",
        _receipts(["TestA"], skipped=["TestB"]),
        total=2,
        base=_receipts(["TestA"], skipped=["TestB"]),
    )
    assert ev.base_coverage_complete is True
    assert ev.base_tests_passed() is True


def test_complete_unfiltered_suite_is_base_coverage() -> None:
    ev = _capture(
        "go test ./...",
        _receipts(["TestA", "TestB", "TestNew"]),
        total=3,
        base=_receipts(["TestA", "TestB"]),
    )
    assert ev.base_coverage_complete is True
    assert ev.base_tests_passed() is True


def test_a_dirty_tree_is_not_bound() -> None:
    ev = _capture(
        "go test ./...",
        _receipts(["TestA"]),
        total=1,
        base=_receipts(["TestA"]),
        clean=False,
    )
    assert ev.tested_sha is None
    assert ev.base_tests_passed() is None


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


def test_reevaluation_without_a_pin_reads_nothing() -> None:
    gh = _RecordingGitHub()
    ev = SimpleNamespace(tested_sha=None, tree_digest=None)
    out = _reevaluate_work_order_checks(
        github=gh,  # type: ignore[arg-type]
        files=PATCHES,
        branch="main",
        checks=[WorkCheck(kind="exports", arg="FormatMoney")],
        evidence=ev,
    )
    assert out is None and gh.refs == []


def test_a_failed_reevaluation_records_every_check_unknown() -> None:
    checks = [WorkCheck(kind="exports", arg="F"), WorkCheck(kind="base_tests_pass")]
    out = engineer._final_or_unknown(None, checks)
    assert [r.status for r in out] == ["unknown", "unknown"]
    assert all("not reusing gate lines" in r.detail for r in out)


def _git(root: Any, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def _repo(tmp_path: Any) -> tuple[Any, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / "a.py").write_text("x = 1\n")
    (root / ".gitignore").write_text("node_modules/\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root, _git(root, "rev-parse", "HEAD")


def test_clean_checkout_at_the_pin_is_the_pin(_repo: tuple[Any, str]) -> None:
    root, sha = _repo
    (root / "node_modules").mkdir()
    (root / "node_modules" / "dep.js").write_text("ignored\n")
    assert engineer._checkout_is(root, sha) is True


def test_a_modified_tracked_file_is_not_the_pin(_repo: tuple[Any, str]) -> None:
    root, sha = _repo
    (root / "a.py").write_text("x = 2\n")
    assert engineer._checkout_is(root, sha) is False


def test_an_untracked_file_is_not_the_pin(_repo: tuple[Any, str]) -> None:
    root, sha = _repo
    (root / "extra.py").write_text("y = 1\n")
    assert engineer._checkout_is(root, sha) is False


def test_scratch_digest_reads_what_is_on_disk(tmp_path: Any) -> None:
    from minions.crews.test_evidence import tree_digest_for

    for f in PATCHES:
        (tmp_path / f.path).write_text(f.content)
    expected = tree_digest_for([(f.path, f.content) for f in PATCHES], tested_sha="s")
    assert engineer._scratch_digest(tmp_path, list(PATCHES), "s") == expected
    (tmp_path / PATCHES[0].path).write_text("tampered\n")
    assert engineer._scratch_digest(tmp_path, list(PATCHES), "s") != expected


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


def test_a_legacy_two_part_key_is_history_not_a_new_pass(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task).model_copy(update={"work_order_checked_key": f"{MERGE_SHA}:pass"})
    report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key == f"{MERGE_SHA}:pass"
    assert report.work_order_outcomes[0].status == "recorded"


def test_a_legacy_unknown_verdict_is_not_final(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task).model_copy(update={"work_order_checked_key": "oldsha:unknown"})
    report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert report.work_order_outcomes[0].status == "passed"  # evaluated live now
    key = store.runs[run.decision_id].work_order_checked_key or ""
    assert key.startswith(f"{MERGE_SHA}:") and key.endswith(":pass")


def test_a_wrong_merge_key_is_never_reported_as_passed(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    forged = f"{'d' * 40}:{order_revision(EXPORTS, None)}:pass"
    run = _run(task).model_copy(update={"work_order_checked_key": forged})
    report, _store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert report.work_order_outcomes[0].status == "recorded"


def test_unreviewed_delivery_is_not_stamped(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task).model_copy(update={"reviewed_head_sha": None})
    report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key is None
    assert "read unverified" in (report.work_order_outcomes[0].reason or "")


def test_a_url_with_github_in_its_path_names_no_pr(tmp_path, monkeypatch, _quiet) -> None:
    task = _task(EXPORTS)
    run = _run(task, pr_url="https://example.invalid/github.com/o/demo/pull/7")
    _report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    assert store.runs[run.decision_id].work_order_checked_key is None


def test_a_new_revision_pass_moves_the_old_failure_to_history(
    tmp_path, monkeypatch, _quiet
) -> None:
    task = _task(EXPORTS)
    old_key = f"{MERGE_SHA}:{order_revision([{'kind': 'exports', 'arg': 'x'}], None)}:failed"
    run = _run(task).model_copy(
        update={"work_order_checked_key": old_key, "work_order_failure_decision_id": "dec-1"}
    )
    _report, store = _sweep(tmp_path, monkeypatch, run, task, _gh())
    after = store.runs[run.decision_id]
    assert after.work_order_failure_decision_id is None
    assert after.work_order_failure_history == ["dec-1"]
    assert (after.work_order_checked_key or "").endswith(":pass")


# ---- 5. sprint floor binding: typed receipts only -------------------------

FLOOR_CHECKS = [{"kind": "exports", "arg": "f"}, {"kind": "test_passes", "arg": "test_f"}]
TASK_ID = "11111111-1111-4111-8111-111111111111"
DEC_ID = "dec-1"


TREE1 = "a" * 64
TREE2 = "b" * 64


def _receipt(kind: str, arg: str, status: str = "pass", **kw: Any) -> dict[str, Any]:
    tree = kw.pop("tree", TREE1)
    r = {
        "decision_id": DEC_ID,
        "task_id": TASK_ID,
        "order_revision": order_revision(FLOOR_CHECKS, tree),
        "kind": kind,
        "arg": arg,
        "text": "",
        "status": status,
        "tested_sha": "sha1",
        "tree_digest": tree,
    }
    r.update(kw)
    return r


STAMP = {
    "pushed_head_sha": "head1",
    "tested_sha": "sha1",
    "tree_digest": TREE1,
    "decision_id": DEC_ID,
    "task_id": TASK_ID,
    "project": "demo",
}


def _floor(
    lines: list[str],
    receipts: list[dict[str, Any]] | None = None,
    tested_sha: str | None = "sha1",
    stamp: dict[str, Any] | None = STAMP,
    task_decision: str = DEC_ID,
    task_project: str = "demo",
    reviewed: str | None = "head1",
    current: str | None = "head1",
    **live: Any,
) -> bool | None:
    task = SimpleNamespace(
        id=TASK_ID,
        decision_id=task_decision,
        project=task_project,
        payload={"work_order": {"checks": FLOOR_CHECKS}},
    )
    run = SimpleNamespace(
        decision_id=DEC_ID,
        project="demo",
        work_order_check_results=lines,
        work_order_check_receipts=receipts or [],
        work_order_receipts_stamp=stamp,
        tested_sha=tested_sha,
        reviewed_head_sha=reviewed,
        gh_head_sha=current,
    )
    return work_order_checks_pass(task, run, **live)  # type: ignore[arg-type]


LINES = ["exports f: pass — defined", "test_passes test_f: pass — receipt"]
GOOD = [_receipt("exports", "f"), _receipt("test_passes", "test_f")]


def test_floor_does_not_credit_a_text_only_test_pass() -> None:
    stamped = LINES[1] + " [evidence tested_sha=sha1 tree=tree1 rev=abc]"
    assert _floor([LINES[0], stamped]) is False


def test_floor_credits_typed_receipts_for_this_order() -> None:
    assert _floor(LINES, GOOD) is True


def test_floor_refuses_receipts_without_a_run_tested_sha() -> None:
    assert _floor(LINES, GOOD, tested_sha=None) is False


def test_floor_refuses_a_receipt_for_another_tested_sha() -> None:
    bad = [GOOD[0], _receipt("test_passes", "test_f", tested_sha="sha2")]
    assert _floor(LINES, bad) is False


def test_floor_refuses_a_receipt_for_a_substituted_test() -> None:
    bad = [GOOD[0], _receipt("test_passes", "test_wrong")]
    assert _floor(LINES, bad) is False


def test_floor_refuses_duplicate_or_extra_receipts() -> None:
    assert _floor(LINES, [*GOOD, GOOD[1]]) is False
    assert _floor(LINES, [*GOOD, _receipt("exports", "g")]) is False


def test_floor_refuses_a_receipt_for_another_order_revision() -> None:
    other = order_revision([{"kind": "test_passes", "arg": "other"}], TREE1)
    bad = [GOOD[0], _receipt("test_passes", "test_f", order_revision=other)]
    assert _floor(LINES, bad) is False


def test_floor_refuses_receipts_of_two_different_trees() -> None:
    bad = [GOOD[0], _receipt("test_passes", "test_f", tree=TREE2)]
    assert _floor(LINES, bad) is False


def test_floor_refuses_a_receipt_for_another_decision() -> None:
    bad = [GOOD[0], _receipt("test_passes", "test_f", decision_id="dec-2")]
    assert _floor(LINES, bad) is False


def test_floor_refuses_receipts_without_the_run_stamp() -> None:
    assert _floor(LINES, GOOD, stamp=None) is False


def test_floor_refuses_a_self_consistent_arbitrary_tree() -> None:
    # Round 3 (Dot): receipts naming their own tree and recomputed hash
    # do not vouch for themselves; the run stamp names the tree.
    fake = [_receipt("exports", "f", tree=TREE2), _receipt("test_passes", "test_f", tree=TREE2)]
    assert _floor(LINES, fake) is False
    assert _floor(LINES, fake, stamp={**STAMP, "tree_digest": "arbitrary"}) is False


def test_floor_refuses_a_task_of_another_decision_or_project() -> None:
    assert _floor(LINES, GOOD, task_decision="dec-2") is False
    assert _floor(LINES, GOOD, task_project="other") is False


def test_floor_refuses_a_stamp_for_another_head() -> None:
    assert _floor(LINES, GOOD, stamp={**STAMP, "tested_sha": "sha2"}) is False


def test_floor_reads_a_failed_receipt_as_a_failure() -> None:
    bad = [GOOD[0], _receipt("test_passes", "test_f", status="fail")]
    assert _floor(LINES, bad) is False


def test_dict_and_workcheck_revisions_agree() -> None:
    as_models = [WorkCheck(kind="exports", arg="f"), WorkCheck(kind="base_tests_pass")]
    as_dicts = [{"kind": "exports", "arg": "f"}, {"kind": "base_tests_pass"}]
    assert order_revision(as_models, "t") == order_revision(as_dicts, "t")


# ---- round 3 -------------------------------------------------------------------


def test_a_wrapper_that_hides_a_failure_is_not_a_pass() -> None:
    receipts = _receipts(["TestA"])
    receipts["failed"] = ["TestB"]
    receipts["failed_ids"] = ["TestB"]
    ev = _capture("go test ./... || true", receipts, total=2, base=_receipts(["TestA", "TestB"]))
    assert ev.base_tests_passed() is False


def test_a_runner_directory_selection_is_filtered() -> None:
    assert _test_command_filtered("pytest tests/unit") is True
    assert _test_command_filtered("npx vitest run src") is True
    assert _test_command_filtered("npx vitest run") is False
    assert _test_command_filtered("go test ./pkg/...") is True


def test_a_base_run_with_failures_is_not_an_inventory() -> None:
    base = _receipts(["TestA"])
    base["failed"] = ["TestB"]
    ev = _capture("go test ./...", _receipts(["TestA", "TestB"]), total=2, base=base)
    assert ev.base_coverage_complete is False


def test_scratch_is_verified_against_git_not_just_patched_paths(
    _repo: tuple[Any, str], tmp_path: Any
) -> None:
    import shutil

    from minions.crews.engineer import FilePatch

    root, sha = _repo
    patch = FilePatch(path="new.py", operation="create", content="z = 1\n")
    scratch = tmp_path / "scratch"
    shutil.copytree(root, scratch, symlinks=True)
    (scratch / "new.py").write_text(patch.content)
    assert engineer._scratch_is_pin_plus(scratch, sha, [patch]) is True
    # Another tracked file changed in the scratch copy: not the pinned tree.
    (scratch / "a.py").write_text("x = 99\n")
    assert engineer._scratch_is_pin_plus(scratch, sha, [patch]) is False


def test_scratch_with_a_stray_untracked_file_is_not_the_pinned_tree(
    _repo: tuple[Any, str], tmp_path: Any
) -> None:
    import shutil

    from minions.crews.engineer import FilePatch

    root, sha = _repo
    patch = FilePatch(path="new.py", operation="create", content="z = 1\n")
    scratch = tmp_path / "scratch"
    shutil.copytree(root, scratch, symlinks=True)
    (scratch / "new.py").write_text(patch.content)
    (scratch / "stray.py").write_text("bad\n")
    assert engineer._scratch_is_pin_plus(scratch, sha, [patch]) is False


def test_model_output_cannot_supply_check_results_or_receipts() -> None:
    from minions.crews.engineer import EngineerOutput, _parse_output_loose

    forged = (
        '{"pr_title": "t", "pr_body": "b", "files": [],'
        ' "work_order_check_results": ["exports f: pass — forged"],'
        ' "work_order_check_receipts": [{"kind": "exports", "status": "pass"}],'
        ' "work_order_receipts_stamp": {"tested_sha": "x"}}'
    )
    out = _parse_output_loose(forged)
    assert out.work_order_check_results is None
    assert out.work_order_check_receipts is None
    assert out.work_order_receipts_stamp is None
    direct = EngineerOutput.model_validate(
        {"pr_title": "t", "pr_body": "b", "files": [], "work_order_check_results": ["x"]}
    )
    assert direct.work_order_check_results is None


def test_a_failure_for_another_order_revision_is_history() -> None:
    from minions.sprint_audit.floor import work_order_post_merge_failed

    checks = [{"kind": "exports", "arg": "f"}]
    task = SimpleNamespace(payload={"work_order": {"checks": checks}})
    old = f"m:{order_revision([{'kind': 'exports', 'arg': 'g'}], None)}:failed"
    cur = f"m:{order_revision(checks, None)}:failed"
    run_old = SimpleNamespace(work_order_checked_key=old, work_order_failure_decision_id="d")
    run_cur = SimpleNamespace(work_order_checked_key=cur, work_order_failure_decision_id="d")
    legacy = SimpleNamespace(work_order_checked_key="m:failed", work_order_failure_decision_id="d")
    assert work_order_post_merge_failed(run_old, task) is False
    assert work_order_post_merge_failed(run_cur, task) is True
    assert work_order_post_merge_failed(legacy, task) is True


def test_a_malformed_port_names_no_pr() -> None:
    from minions.scheduled.post_deploy_verify import _github_pr_parts

    assert _github_pr_parts("https://github.com:99999999/o/r/pull/7") is None
    assert _github_pr_parts("https://github.com:abc/o/r/pull/7") is None


# ---- round 4 -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "full"),
    [
        ("go test ./...", True),
        ("go test -race ./...", True),
        ("pytest -q", True),
        ("python -m pytest -q", True),
        ("pytest --ignore=tests/integration -q", False),
        ("npm test -- src/unit", False),
        ("npm test", False),
        ("make test", False),
        ("pytest -c custom.ini", False),
    ],
)
def test_full_suite_is_claimed_only_for_known_whole_tree_commands(command: str, full: bool) -> None:
    assert engineer._known_full_suite(command) is full


def test_an_opaque_script_is_not_full_suite_coverage() -> None:
    ev = _capture("npm test", _receipts(["a"]), total=1, base=_receipts(["a"]))
    assert ev.base_coverage_complete is False


def test_the_floor_needs_the_pushed_head_to_be_the_reviewed_head() -> None:
    assert _floor(LINES, GOOD, reviewed="head2") is False
    assert _floor(LINES, GOOD, reviewed=None) is False
    assert _floor(LINES, GOOD, current="head3") is False
    assert _floor(LINES, GOOD, stamp={**STAMP, "pushed_head_sha": None}) is False


def test_the_stamp_is_bound_to_the_runs_own_write() -> None:
    stamp = {"tested_sha": "base1", "tree_digest": TREE1}
    bound = engineer._bind_stamp_to_push(
        stamp=stamp, write_sha="pushed1", in_place=False, base_sha="base1"
    )
    assert bound is not None and bound["pushed_head_sha"] == "pushed1"
    # A fresh branch created on another base than the tested one.
    assert (
        engineer._bind_stamp_to_push(stamp=stamp, write_sha="p", in_place=False, base_sha="x")
        is None
    )
    # No proven write: nothing binds.
    assert (
        engineer._bind_stamp_to_push(stamp=stamp, write_sha=None, in_place=True, base_sha=None)
        is None
    )


def test_preflight_scratch_is_verified_against_git(_repo: tuple[Any, str], tmp_path: Any) -> None:
    import shutil

    from minions.crews.engineer import FilePatch
    from minions.preflight.runner import _scratch_is_commit_plus

    root, _sha = _repo
    patch = FilePatch(path="new.py", operation="create", content="z = 1\n")
    scratch = tmp_path / "pf"
    shutil.copytree(root, scratch, symlinks=True)
    (scratch / "new.py").write_text(patch.content)
    assert _scratch_is_commit_plus(scratch, [patch]) is True
    (scratch / "a.py").write_text("x = 7\n")
    assert _scratch_is_commit_plus(scratch, [patch]) is False


def test_a_failure_id_without_a_binding_key_is_history() -> None:
    from minions.sprint_audit.floor import work_order_post_merge_failed

    task = SimpleNamespace(payload={"work_order": {"checks": [{"kind": "exports", "arg": "f"}]}})
    run = SimpleNamespace(work_order_checked_key=None, work_order_failure_decision_id="d")
    assert work_order_post_merge_failed(run, task) is False


# ---- round 5 -------------------------------------------------------------------


class _Writes:
    """Contents writes whose responses name each commit and its parents.
    ``foreign`` makes another commit land before the given write."""

    def __init__(self, foreign_before: int | None = None) -> None:
        self.head = "base1"
        self.n = 0
        self.foreign_before = foreign_before

    def get_file_sha(self, *, path: str, branch: str) -> None:
        return None

    def update_file_commit(self, **_kw: Any) -> dict[str, Any]:
        if self.foreign_before == self.n:
            self.head = "someone-elses-commit"
        self.n += 1
        sha = f"w{self.n}"
        out = {"sha": sha, "parents": [self.head], "tree": f"t{self.n}"}
        self.head = sha
        return out


def _files(k: int) -> list[Any]:
    from minions.crews.engineer import FilePatch

    return [FilePatch(path=f"f{i}.py", operation="create", content="x\n") for i in range(k)]


def test_a_fresh_write_chain_binds_its_last_commit() -> None:
    sha, ok = engineer._write_fresh_files(
        _Writes(), branch="b", files=_files(3), message="m", base_sha="base1"
    )
    assert (sha, ok) == ("w3", True)


def test_a_commit_landing_between_writes_leaves_the_proof_unbound() -> None:
    sha, ok = engineer._write_fresh_files(
        _Writes(foreign_before=1), branch="b", files=_files(3), message="m", base_sha="base1"
    )
    assert (sha, ok) == (None, False)


def test_a_client_without_write_receipts_binds_nothing() -> None:
    class _Plain:
        def get_file_sha(self, *, path: str, branch: str) -> None:
            return None

        def update_file(self, **_kw: Any) -> str:
            return "w1"

    assert engineer._write_fresh_files(
        _Plain(), branch="b", files=_files(1), message="m", base_sha="base1"
    ) == (None, False)


def test_a_later_branch_read_is_never_the_source_of_identity() -> None:
    import inspect

    src = inspect.getsource(engineer._bind_stamp_to_push)
    assert "get_branch_ref" not in src


def _pf_repo(tmp_path: Any) -> Any:
    import json

    repo = tmp_path / "pfrepo"
    repo.mkdir()
    (repo / "package.json").write_text(json.dumps({"name": "x"}))
    (repo / ".gitignore").write_text("out/\n")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _pf_manifest(build: str) -> Any:
    from minions.preflight.models import NetworkPosture, PreflightConfig

    cfg = PreflightConfig(
        install="true", build=build, test="grep -q x package.json", network=NetworkPosture.ALLOW
    )
    return type("_M", (), {"name": "p", "preflight": cfg})()


def test_a_build_that_rewrites_a_tracked_file_unbinds_the_test(tmp_path: Any) -> None:
    from minions.preflight.runner import run_preflight

    repo = _pf_repo(tmp_path)
    report = run_preflight(
        patches=[],
        manifest=_pf_manifest("""printf '{"name":"x","v":2}' > package.json"""),
        repo_clone=repo,
    )
    assert report.ok
    assert report.scratch_verified is False


def test_build_output_that_git_ignores_keeps_the_test_bound(tmp_path: Any) -> None:
    from minions.preflight.runner import run_preflight

    repo = _pf_repo(tmp_path)
    report = run_preflight(
        patches=[], manifest=_pf_manifest("mkdir -p out && echo b > out/b.js"), repo_clone=repo
    )
    assert report.ok
    assert report.scratch_verified is True


def test_the_live_head_read_in_this_pass_decides_the_checks() -> None:
    # Dot's probe: stamp, cache and review all at the old head while
    # GitHub reports the PR at a new head in this same pass.
    assert _floor(LINES, GOOD) is True  # no read in this pass: unchanged
    assert _floor(LINES, GOOD, live_head="head1") is True
    assert _floor(LINES, GOOD, live_head="new-head") is False
    assert _floor(LINES, GOOD, live_head=None) is False


def test_a_failure_for_another_merge_does_not_decide_the_current_floor() -> None:
    from minions.crews.test_evidence import order_revision
    from minions.sprint_audit.floor import work_order_post_merge_failed

    checks = [{"kind": "exports", "arg": "f"}]
    task = SimpleNamespace(payload={"work_order": {"checks": checks}})
    rev = order_revision(checks, None)
    run = SimpleNamespace(work_order_checked_key=f"merge1:{rev}:failed")
    assert work_order_post_merge_failed(run, task) is True
    assert work_order_post_merge_failed(run, task, live_merge="merge1") is True
    assert work_order_post_merge_failed(run, task, live_merge="merge2") is False
    assert work_order_post_merge_failed(run, task, live_merge=None) is False


def test_the_correction_pass_carries_the_live_head_and_merge() -> None:
    from minions.sprint_audit.window_correction import gather_correction_prs

    class _G:
        def get_pull_request(self, n: int) -> Any:
            return SimpleNamespace(merged=True, head_sha="h9", merge_commit_sha="m9")

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[Any]:
            return []

    plan = SimpleNamespace(original=None, corrected=None)
    t = SimpleNamespace(pr_number=4, id="t4")
    out = gather_correction_prs(plan, [t], lambda _t: None, _G())  # type: ignore[arg-type]
    assert out[0].head_sha == "h9" and out[0].merge_commit_sha == "m9"


def _floor_merged_count(live_head: str) -> int:
    """Dot's round-4 probe through ``evaluate_floors``: a valid stamp,
    cache and review all at ``head1``; GitHub reports the merged PR at
    ``live_head`` in the same pass."""
    from datetime import timedelta
    from uuid import UUID

    from minions.models.task import Task
    from minions.sprint_audit.floor import evaluate_floors
    from minions.sprints.window import SprintWindow
    from tests.test_d3b_receipt_integrity import START, _verdict, decision

    d = decision(1, project="demo")
    dec = str(d.id)
    task = Task(
        id=UUID(TASK_ID), decision_id=d.id, project="demo", category="feature", title="t",
        description="d", owner_role="engineer", status="review", pr_number=7,
        pr_url="https://github.com/o/r/pull/7",
        payload={"work_order": {"checks": FLOOR_CHECKS}},
    )  # fmt: skip
    run = SimpleNamespace(
        decision_id=dec,
        project="demo",
        work_order_check_results=LINES,
        work_order_check_receipts=[{**r, "decision_id": dec} for r in GOOD],
        work_order_receipts_stamp={**STAMP, "decision_id": dec},
        tested_sha="sha1",
        reviewed_head_sha="head1",
        gh_head_sha="head1",
        work_order_checked_key=None,
        work_order_failure_decision_id=None,
    )

    class _G:
        def get_pull_request(self, n: int) -> Any:
            return SimpleNamespace(merged=True, head_sha=live_head, merge_commit_sha="m1")

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[Any]:
            return [{"filename": "src/a.py", "additions": 40, "deletions": 2, "patch": "@@\n+x"}]

    window = SprintWindow(START - timedelta(hours=1), START + timedelta(hours=1))
    out = evaluate_floors(
        decisions=[d],
        tasks_for=lambda _d: [task],
        github_for=lambda _d: _G(),
        questions=[],
        save_question=lambda _q: None,
        run_for=lambda _t: run,
        verdict_for=lambda _d, _n, _h: _verdict(),
        crew_merging_for=lambda _d: True,
        is_closed=lambda _d, _t: False,
        window_for=lambda _d: window,
        record=lambda _e: None,
        now=START,
    )
    return out[0].merged


def test_the_floor_uses_the_live_head_it_already_read() -> None:
    assert _floor_merged_count("head1") == 1
    assert _floor_merged_count("new-head") == 0
