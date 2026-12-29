"""pr-claims-verification task 5 (D5): suite counts in preflight.

Three layers, mirroring how the base-test runner is tested:

* the pure parser (``crews/suite_counts.parse_suite_counts``): each
  stack's summary line parses, garbled output and ``go test`` output
  parse to ``None`` (unrecorded, never zero);
* the counts-only base pass (``_run_base_suite_counts``): one test
  step on the unpatched base tree, parsed the same way;
* the gate wiring: head counts are parsed from the preflight test
  step's output, the base pass is attempted only when the head counts
  parsed (exactly once, however the gate ends), and both counts land
  on the engineer run record (``EngineerResult`` and the persisted
  ``EngineerRunRecord``).
"""

from __future__ import annotations

import json as json_lib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from minions.crews import engineer
from minions.crews.engineer import (
    EngineerOutput,
    EngineerResult,
    FilePatch,
    _run_base_suite_counts,
    _run_preflight_gate,
    run_engineer_crew,
)
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.crews.suite_counts import SuiteCounts, parse_suite_counts
from minions.github.client import GitHubClient
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest
from minions.preflight.models import (
    NetworkPosture,
    PreflightReport,
    PreflightStepResult,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

# ---- the parser ---------------------------------------------------------------


def test_pytest_summary_line_parses() -> None:
    counts = parse_suite_counts("===== 41 passed, 2 failed, 3 skipped in 1.23s =====\n")
    assert counts == SuiteCounts(passed=41, failed=2, skipped=3, total=46)


def test_pytest_summary_without_failed_or_skipped() -> None:
    counts = parse_suite_counts("41 passed in 0.50s\n")
    assert counts == SuiteCounts(passed=41, failed=0, skipped=0, total=41)


def test_pytest_collected_line_is_the_total() -> None:
    output = (
        "collected 50 items\n"
        "tests/test_x.py ....s\n"
        "===== 41 passed, 3 skipped, 6 deselected in 1.00s =====\n"
    )
    counts = parse_suite_counts(output)
    assert counts is not None
    assert (counts.passed, counts.failed, counts.skipped) == (41, 0, 3)
    assert counts.total == 50


def test_pytest_last_summary_wins() -> None:
    output = "===== 1 passed in 0.10s =====\nnoise\n===== 9 passed, 1 skipped in 0.20s =====\n"
    counts = parse_suite_counts(output)
    assert counts is not None and counts.passed == 9 and counts.skipped == 1


def test_vitest_summary_line_parses() -> None:
    output = (
        " Test Files  2 passed (2)\n"
        "      Tests  1 failed | 41 passed | 3 skipped (45)\n"
        "   Duration  1.23s\n"
    )
    counts = parse_suite_counts(output)
    assert counts == SuiteCounts(passed=41, failed=1, skipped=3, total=45)


def test_vitest_test_files_line_alone_is_not_a_summary() -> None:
    assert parse_suite_counts(" Test Files  2 passed (2)\n") is None


def test_jest_summary_line_parses() -> None:
    output = (
        "Test Suites: 1 failed, 1 passed, 2 total\n"
        "Tests:       1 failed, 41 passed, 3 skipped, 45 total\n"
        "Snapshots:   0 total\n"
    )
    counts = parse_suite_counts(output)
    assert counts == SuiteCounts(passed=41, failed=1, skipped=3, total=45)


def test_garbled_output_is_none() -> None:
    assert parse_suite_counts("something went wrong\nno counts here\n") is None
    assert parse_suite_counts("") is None
    assert parse_suite_counts(None) is None
    # Prose mentioning counts is not a summary line.
    assert parse_suite_counts("3 passed tests were deleted\n") is None


def test_go_test_output_is_none() -> None:
    assert parse_suite_counts("ok  \texample.com/tally\t0.123s\n") is None
    verbose = "--- PASS: TestSplit (0.00s)\n--- FAIL: TestMoney (0.00s)\nFAIL\n"
    assert parse_suite_counts(verbose) is None


# ---- the counts-only base pass --------------------------------------------------


def test_base_pass_runs_the_test_step_on_the_unpatched_tree(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("base tree\n")
    config = SimpleNamespace(
        enabled=True,
        test="python3 -c \"print('===== 40 passed, 1 failed, 3 skipped in 0.10s =====')\"",
        timeout_seconds=30,
        network=NetworkPosture.ALLOW,
    )
    counts = _run_base_suite_counts(manifest=_manifest(), repo_clone=tmp_path, config=config)
    assert counts == SuiteCounts(passed=40, failed=1, skipped=3, total=44)


def test_base_pass_without_a_test_step_is_none(tmp_path: Path) -> None:
    for config in (
        SimpleNamespace(enabled=True, test=None, timeout_seconds=30, network=NetworkPosture.ALLOW),
        SimpleNamespace(
            enabled=False, test="pytest", timeout_seconds=30, network=NetworkPosture.ALLOW
        ),
    ):
        assert (
            _run_base_suite_counts(manifest=_manifest(), repo_clone=tmp_path, config=config) is None
        )


# ---- gate wiring -----------------------------------------------------------------

HEAD_OUTPUT = "===== 41 passed, 2 failed, 3 skipped in 1.23s ====="
BASE_COUNTS = SuiteCounts(passed=40, failed=1, skipped=3, total=44)


def _decision() -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="x",
        rationale="y",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        status=DecisionStatus.APPROVED,
    )


def _manifest():
    return load_manifest(REPO_ROOT / "projects" / "demo.yaml")


def _report(*, ok: bool, test_output: str) -> PreflightReport:
    return PreflightReport(
        project="Demo",
        commit_sha="abc",
        network_posture=NetworkPosture.ALLOW,
        ok=ok,
        steps=[
            PreflightStepResult(
                step="test",
                command="pytest -q",
                exit_code=0 if ok else 1,
                stdout_tail=test_output,
                ok=ok,
            )
        ],
    )


def _gate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    report: PreflightReport,
    base: SuiteCounts | None,
    api_key: str | None = "k",
):
    calls: list[dict[str, Any]] = []

    def fake_base_counts(**kwargs: Any) -> SuiteCounts | None:
        calls.append(kwargs)
        return base

    monkeypatch.setattr(
        "minions.working_tree.resolve_working_tree",
        lambda manifest, cache_dir=None, **_kw: tmp_path,
        raising=False,
    )
    monkeypatch.setattr("minions.preflight.runner.run_preflight", lambda **_kw: report)
    monkeypatch.setattr(engineer, "_run_base_suite_counts", fake_base_counts)
    files, state, skip = _run_preflight_gate(
        decision=_decision(),
        manifest=_manifest(),
        github=None,  # type: ignore[arg-type]
        api_key=api_key,
        eng_min=None,  # type: ignore[arg-type]
        allowed_files=[],
        task=None,
        retry_attempt=0,
    )
    return state, skip, calls


def test_gate_records_head_and_base_counts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state, skip, calls = _gate(
        monkeypatch, tmp_path, report=_report(ok=True, test_output=HEAD_OUTPUT), base=BASE_COUNTS
    )
    assert skip is None
    assert state["suite_counts_head"] == SuiteCounts(passed=41, failed=2, skipped=3, total=46)
    assert state["suite_counts_base"] == BASE_COUNTS
    assert len(calls) == 1


def test_gate_head_unparseable_attempts_no_base_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state, skip, calls = _gate(
        monkeypatch,
        tmp_path,
        report=_report(ok=True, test_output="ok  \texample.com/tally\t0.123s"),
        base=BASE_COUNTS,
    )
    assert skip is None
    assert state["suite_counts_head"] is None
    assert state["suite_counts_base"] is None
    assert calls == []


def test_gate_base_unparseable_records_head_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state, skip, calls = _gate(
        monkeypatch, tmp_path, report=_report(ok=True, test_output=HEAD_OUTPUT), base=None
    )
    assert skip is None
    assert state["suite_counts_head"] is not None
    assert state["suite_counts_base"] is None
    assert len(calls) == 1


def test_gate_failure_still_records_counts_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state, skip, calls = _gate(
        monkeypatch,
        tmp_path,
        report=_report(ok=False, test_output=HEAD_OUTPUT),
        base=BASE_COUNTS,
        api_key=None,
    )
    assert skip is not None
    assert state["suite_counts_head"] is not None
    assert state["suite_counts_base"] == BASE_COUNTS
    assert len(calls) == 1


# ---- the run record ---------------------------------------------------------------


def test_result_defaults_leave_counts_unrecorded() -> None:
    result = EngineerResult(decision_id="d1")
    assert result.suite_counts_base is None
    assert result.suite_counts_head is None


def test_run_record_store_carries_the_counts(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    head = SuiteCounts(passed=41, failed=2, skipped=3, total=46)
    result = EngineerResult(decision_id="d1", suite_counts_head=head, suite_counts_base=BASE_COUNTS)
    record = store.save(result, project="Demo")
    assert record.suite_counts_head == head
    assert record.suite_counts_base == BASE_COUNTS
    loaded = store.get("d1")
    assert loaded is not None
    assert loaded.suite_counts_head == head
    assert loaded.suite_counts_base == BASE_COUNTS


def test_run_record_store_without_counts_stays_unrecorded(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    record = store.save(EngineerResult(decision_id="d2"), project="Demo")
    assert record.suite_counts_head is None
    assert record.suite_counts_base is None


def _live_handler(captured: dict[str, Any]):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        captured.setdefault("routes", []).append((req.method, path))
        if req.method == "GET" and path == "/repos/org/repo":
            return httpx.Response(
                200,
                json={
                    "full_name": "org/repo",
                    "default_branch": "main",
                    "private": False,
                    "html_url": "u",
                },
            )
        if req.method == "GET" and path.startswith("/repos/org/repo/contents/"):
            return httpx.Response(404, json={"message": "Not Found"})
        if req.method == "GET" and path == "/repos/org/repo/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "basesha"}})
        return httpx.Response(500, json={"message": f"unexpected: {req.method} {path}"})

    return handler


def test_preflight_skip_result_carries_the_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    head = SuiteCounts(passed=41, failed=2, skipped=3, total=46)
    state: dict[str, object] = {
        "attempted": True,
        "ok": False,
        "step": "test",
        "tail": HEAD_OUTPUT,
        "command": "pytest -q",
        "retries": 0,
        "adjustments": [],
        "steps": [],
        "tested_sha": None,
        "suite_counts_head": head,
        "suite_counts_base": BASE_COUNTS,
    }
    monkeypatch.setattr(
        engineer,
        "_run_preflight_gate",
        lambda **_kw: ([], state, "preflight failed on step 'test'"),
    )
    captured: dict[str, Any] = {}
    client = GitHubClient(
        token="x", repo="org/repo", transport=httpx.MockTransport(_live_handler(captured))
    )
    override = EngineerOutput(
        pr_title="feat: x",
        pr_body="x",
        files=[FilePatch(path="x.md", content="hi", operation="create")],
    )
    result = run_engineer_crew(
        _decision(),
        _manifest(),
        github=client,
        dry_run=False,
        api_key=None,
        output_override=override,
    )
    assert result.skipped is True
    assert result.suite_counts_head == head
    assert result.suite_counts_base == BASE_COUNTS
    # The recorded state round-trips through JSON (the persisted record).
    assert json_lib.loads(result.model_dump_json())["suite_counts_head"]["passed"] == 41
