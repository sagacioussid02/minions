"""pr-claims-verification task 4 (D4): the base-test production runner.

Three layers, mirroring how the preflight gate is tested:

* the scoped-command builder and the per-stack outcome parsers (the
  red-team adaptation: machine-readable reporters — pytest JUnit XML,
  vitest JSON, go test -json — with the spec's log-line parsing as the
  fallback for step shapes that cannot carry the reporter flags);
* the wiring in ``_run_base_test_check`` with a fake runner: a fail
  verdict is computed from the run's own change set (head vs base
  content, the work order's checks and adds_symbols), recorded as
  rendered lines, and recomputed on the repair path;
* the hold: a fail labels the PR ``minions:needs-approval`` and comments
  naming the tests that passed on base, through the same ensure-label +
  comment path as the assertion hold; pass / unknown / exempt do not.
"""

from __future__ import annotations

import json as json_lib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from minions.crews.assertion_guard import HOLD_LABEL
from minions.crews.base_test_check import BaseRun, BaseTestResult
from minions.crews.engineer import (
    EngineerOutput,
    FilePatch,
    _base_test_lines,
    _hold_for_base_tests,
    _parse_go_test_json,
    _parse_pytest_junitxml,
    _parse_scoped_output_fallback,
    _parse_vitest_json,
    _run_base_test_check,
    _scoped_base_test_command,
    run_engineer_crew,
)
from minions.github.client import GitHubClient
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest
from minions.models.task import Task

REPO_ROOT = Path(__file__).resolve().parents[1]

PY_BASE = "def test_existing():\n    assert split(10, 2) == 5\n"
PY_HEAD = PY_BASE + "\ndef test_format_money():\n    assert format_money(500) == '5.00'\n"


def _decision() -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="Add format_money",
        rationale="y",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        status=DecisionStatus.APPROVED,
    )


def _manifest():
    return load_manifest(REPO_ROOT / "projects" / "demo.yaml")


def _task(payload: dict[str, Any] | None = None) -> Task:
    return Task(
        decision_id=uuid4(),
        project="Demo",
        category="feature",
        title="Add format_money",
        description="...",
        owner_role="engineer",
        payload=payload or {},
    )


class _GH:
    """GitHub fake: base contents by path, plus the hold surface."""

    def __init__(self, base: dict[str, str] | None = None) -> None:
        self.base = base or {}
        self.labels: list[str] = []
        self.comments: list[str] = []
        self.ensured: list[str] = []

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self.base.get(path)

    def ensure_label(self, *, name: str, **_: Any) -> None:
        self.ensured.append(name)

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels.extend(labels)

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)


def _files() -> list[FilePatch]:
    return [
        FilePatch(path="src/tally.py", content="def format_money(c):\n    return '5.00'\n"),
        FilePatch(path="tests/test_tally.py", content=PY_HEAD, operation="update"),
    ]


def _check(runner, *, task: Task | None = None, read_branch: str = "main", gh: _GH | None = None):
    return _run_base_test_check(
        github=(gh or _GH({"tests/test_tally.py": PY_BASE})),  # type: ignore[arg-type]
        manifest=_manifest(),
        decision=_decision(),
        allowed_files=_files(),
        read_branch=read_branch,
        task=task,
        run_on_base=runner,
    )


# ---- scoped command: the reporter adaptation --------------------------------


def test_scoped_pytest_carries_junitxml_and_file_args() -> None:
    scoped = _scoped_base_test_command("pytest -q", ["tests/test_tally.py"])
    assert scoped is not None
    assert scoped.reporter == "pytest-junit"
    assert "--junitxml=" in scoped.command and "tests/test_tally.py" in scoped.command


def test_scoped_vitest_carries_json_reporter_and_run() -> None:
    scoped = _scoped_base_test_command("npx vitest", ["src/tally.test.ts"])
    assert scoped is not None
    assert scoped.reporter == "vitest-json"
    assert "vitest run" in scoped.command
    assert "--reporter=json" in scoped.command and "--outputFile=" in scoped.command


def test_scoped_go_carries_json_and_the_files_package() -> None:
    scoped = _scoped_base_test_command("go test ./...", ["internal/tally/tally_test.go"])
    assert scoped is not None
    assert scoped.reporter == "go-json"
    assert "-json" in scoped.command and "./internal/tally" in scoped.command


def test_chained_step_falls_back_to_log_line_parsing() -> None:
    scoped = _scoped_base_test_command("make setup && pytest -q", ["tests/test_tally.py"])
    assert scoped is not None
    assert scoped.reporter == "fallback"
    assert "-rf" in scoped.command and "tests/test_tally.py" in scoped.command


def test_unrecognisable_step_scopes_to_nothing() -> None:
    assert _scoped_base_test_command("make check", ["tests/test_tally.py"]) is None


# ---- parsers ------------------------------------------------------------------


def test_junitxml_separates_assertion_failures_from_errors() -> None:
    xml = (
        '<testsuites><testsuite name="pytest">'
        '<testcase classname="t" name="test_format_money">'
        "<failure>assert '4.99' == '5.00'</failure></testcase>"
        '<testcase classname="t" name="test_broken">'
        '<error message="ImportError: no module">trace</error></testcase>'
        '<testcase classname="t" name="test_existing"/>'
        "</testsuite></testsuites>"
    )
    run = _parse_pytest_junitxml(xml)
    assert run is not None
    assert list(run.failed_assertion) == ["test_format_money"]
    assert list(run.passed) == ["test_existing"]
    assert "ImportError" in run.error_texts()["test_broken"]


def test_junitxml_unparseable_is_none() -> None:
    assert _parse_pytest_junitxml("not xml at all") is None
    assert _parse_pytest_junitxml("<testsuites/>") is None


def test_vitest_json_per_test_status_and_suite_error() -> None:
    payload = {
        "testResults": [
            {
                "name": "/repo/src/tally.test.ts",
                "status": "failed",
                "assertionResults": [
                    {"title": "formats money", "status": "failed", "failureMessages": ["x"]},
                    {"title": "splits", "status": "passed", "failureMessages": []},
                ],
            },
            {
                "name": "/repo/src/new.test.ts",
                "status": "failed",
                "message": "Cannot find module './new'",
                "assertionResults": [],
            },
        ]
    }
    run = _parse_vitest_json(
        json_lib.dumps(payload),
        candidates_by_file={"src/new.test.ts": ["creates money"]},
    )
    assert run is not None
    assert list(run.failed_assertion) == ["formats money"]
    assert list(run.passed) == ["splits"]
    assert "Cannot find module" in run.error_texts()["creates money"]


def test_vitest_json_unparseable_is_none() -> None:
    assert _parse_vitest_json("{nope", candidates_by_file={}) is None


def test_go_json_per_test_fail_and_pass() -> None:
    lines = "\n".join(
        json_lib.dumps(e)
        for e in [
            {"Action": "run", "Package": "tally", "Test": "TestFormatMoney"},
            {"Action": "output", "Package": "tally", "Test": "TestFormatMoney", "Output": "x"},
            {"Action": "fail", "Package": "tally", "Test": "TestFormatMoney"},
            {"Action": "pass", "Package": "tally", "Test": "TestSplit"},
        ]
    )
    run = _parse_go_test_json(lines, candidates=["TestFormatMoney", "TestSplit"])
    assert run is not None
    assert list(run.failed_assertion) == ["TestFormatMoney"]
    assert list(run.passed) == ["TestSplit"]
    assert run.error_texts() == {}


def test_go_json_build_failure_errors_every_candidate() -> None:
    lines = "\n".join(
        json_lib.dumps(e)
        for e in [
            {"Action": "output", "Package": "tally", "Output": "# tally [tally.test]\n"},
            {"Action": "output", "Package": "tally", "Output": "FAIL tally [build failed]\n"},
            {"Action": "fail", "Package": "tally"},
        ]
    )
    run = _parse_go_test_json(lines, candidates=["TestFormatMoney"])
    assert run is not None
    assert list(run.failed_assertion) == []
    assert set(run.error_texts()) == {"TestFormatMoney"}


def test_go_json_unparseable_is_none() -> None:
    assert _parse_go_test_json("--- FAIL: TestX\n", candidates=["TestX"]) is None


def test_fallback_parses_pytest_and_go_log_lines() -> None:
    run = _parse_scoped_output_fallback(
        "FAILED tests/test_tally.py::test_format_money - assert x\n"
        "ERROR tests/test_tally.py::test_broken - ImportError\n"
        "1 failed, 1 error",
        "pytest",
    )
    assert run is not None
    assert list(run.failed_assertion) == ["test_format_money"]
    assert set(run.error_texts()) == {"test_broken"}
    go = _parse_scoped_output_fallback(
        "--- FAIL: TestFormatMoney (0.00s)\n--- PASS: TestSplit\n", "go"
    )
    assert go is not None
    assert list(go.failed_assertion) == ["TestFormatMoney"] and list(go.passed) == ["TestSplit"]
    assert _parse_scoped_output_fallback("all quiet", "pytest") is None


# ---- wiring with a fake runner -------------------------------------------------


def test_fail_verdict_from_fake_runner_and_recorded_lines() -> None:
    calls: list[list[str]] = []

    def runner(files: list[str]) -> BaseRun:
        calls.append(files)
        return BaseRun(passed=["test_format_money"])

    result = _check(runner)
    assert result.status == "fail"
    assert result.passed_on_base == ("test_format_money",)
    assert calls == [["tests/test_tally.py"]]
    assert _base_test_lines(result) == [
        "base tests pass: fail — new test(s) passed on base, so they do not "
        "test the change: `test_format_money`"
    ]


@pytest.mark.parametrize(
    "run,status",
    [
        (BaseRun(failed_assertion=["test_format_money"]), "pass"),
        (BaseRun(errored={"test_format_money": "ImportError"}), "unknown"),
        (None, "unknown"),
    ],
)
def test_pass_unknown_verdicts_from_fake_runner(run: BaseRun | None, status: str) -> None:
    result = _check(lambda _files: run)
    assert result.status == status


def test_exempt_work_order_never_calls_the_runner() -> None:
    task = _task({"work_order": {"checks": [{"kind": "exports", "arg": "FormatMoney"}]}})

    def runner(_files: list[str]) -> BaseRun:
        raise AssertionError("runner must not be called for an exempt order")

    result = _check(runner, task=task)
    assert result.status == "exempt"


def test_adds_symbols_reach_the_unknown_reason() -> None:
    task = _task({"work_order": {"adds_symbols": ["format_money"]}})
    run = BaseRun(errored={"test_format_money": "ImportError: cannot import name 'format_money'"})
    result = _check(lambda _files: run, task=task)
    assert result.status == "unknown"
    assert "errored on missing format_money" in result.detail


def test_repair_path_recomputes_for_its_own_change_set() -> None:
    # In place: the base content is the PR head's version of the test
    # file (read_branch = the PR branch), and the repair's own new test
    # is the candidate — the verdict is recomputed, not inherited.
    gh = _GH({"tests/test_tally.py": PY_HEAD})
    repair_files = [
        FilePatch(
            path="tests/test_tally.py",
            content=PY_HEAD + "\ndef test_rounds():\n    assert round_money(1) == 1\n",
            operation="update",
        )
    ]
    seen: list[list[str]] = []

    def runner(files: list[str]) -> BaseRun:
        seen.append(files)
        return BaseRun(passed=["test_rounds"])

    result = _run_base_test_check(
        github=gh,  # type: ignore[arg-type]
        manifest=_manifest(),
        decision=_decision(),
        allowed_files=repair_files,
        read_branch="minions/eng/fix-1",
        task=None,
        target_branch="minions/eng/fix-1",
        run_on_base=runner,
    )
    assert result.status == "fail"
    assert result.passed_on_base == ("test_rounds",)
    assert seen == [["tests/test_tally.py"]]


# ---- the hold -------------------------------------------------------------------


def test_hold_labels_and_comments_naming_the_passed_tests() -> None:
    gh = _GH()
    result = BaseTestResult(
        "fail",
        "new test(s) passed on base",
        passed_on_base=("test_format_money",),
    )
    _hold_for_base_tests(gh, 7, result)  # type: ignore[arg-type]
    assert gh.ensured == [HOLD_LABEL]
    assert gh.labels == [HOLD_LABEL]
    assert len(gh.comments) == 1
    assert "test_format_money" in gh.comments[0]
    assert "pass without the change" in gh.comments[0]


# ---- end to end: fail holds the opened PR, pass does not -----------------------


def _live_handler(captured: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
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
        if req.method == "GET" and path == "/repos/org/repo/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "basesha"}})
        if req.method == "GET" and path.startswith("/repos/org/repo/git/ref/heads/minions/"):
            return httpx.Response(404, json={"message": "Not Found"})
        if req.method == "POST" and path == "/repos/org/repo/git/refs":
            return httpx.Response(201, json={"object": {"sha": "basesha"}})
        if req.method == "GET" and path.startswith("/repos/org/repo/contents/"):
            return httpx.Response(404, json={"message": "Not Found"})
        if req.method == "PUT" and path.startswith("/repos/org/repo/contents/"):
            return httpx.Response(201, json={"commit": {"sha": "newcommit"}})
        if req.method == "GET" and path == "/repos/org/repo/pulls":
            return httpx.Response(200, json=[])
        if req.method == "POST" and path == "/repos/org/repo/pulls":
            body = json_lib.loads(req.content)
            return httpx.Response(
                201,
                json={
                    "number": 9,
                    "title": body["title"],
                    "body": body["body"],
                    "state": "open",
                    "head": {"ref": body["head"]},
                    "base": {"ref": "main"},
                    "draft": True,
                    "html_url": "https://github.com/org/repo/pull/9",
                },
            )
        if req.method == "POST" and path == "/repos/org/repo/labels":
            captured.setdefault("labels_created", []).append(json_lib.loads(req.content))
            return httpx.Response(201, json={})
        if req.method == "POST" and path == "/repos/org/repo/issues/9/labels":
            captured.setdefault("labels_added", []).append(json_lib.loads(req.content))
            return httpx.Response(200, json=[])
        if req.method == "POST" and path == "/repos/org/repo/issues/9/comments":
            captured.setdefault("comments", []).append(json_lib.loads(req.content)["body"])
            return httpx.Response(201, json={})
        return httpx.Response(500, json={"message": f"unexpected: {req.method} {path}"})

    return handler


def _live_run(monkeypatch: pytest.MonkeyPatch, verdict: BaseTestResult):
    from minions.crews import engineer

    monkeypatch.setattr(engineer, "_run_base_test_check", lambda **_kw: verdict)
    captured: dict[str, Any] = {}
    client = GitHubClient(
        token="x", repo="org/repo", transport=httpx.MockTransport(_live_handler(captured))
    )
    override = EngineerOutput(
        pr_title="feat: format money",
        pr_body="Adds format_money with tests.",
        files=_files(),
    )
    result = run_engineer_crew(
        _decision(),
        _manifest(),
        github=client,
        dry_run=False,
        api_key=None,
        output_override=override,
    )
    return result, captured


def test_live_run_holds_pr_on_base_test_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    verdict = BaseTestResult(
        "fail",
        "new test(s) passed on base, so they do not test the change: `test_format_money`",
        passed_on_base=("test_format_money",),
    )
    result, captured = _live_run(monkeypatch, verdict)
    assert result.pr_number == 9
    assert result.base_test_checks == _base_test_lines(verdict)
    assert captured.get("labels_added") == [{"labels": [HOLD_LABEL]}]
    hold_comments = [c for c in captured.get("comments", []) if "pass without the change" in c]
    assert len(hold_comments) == 1 and "test_format_money" in hold_comments[0]


@pytest.mark.parametrize("status", ["pass", "unknown", "exempt"])
def test_live_run_does_not_hold_on_other_verdicts(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    verdict = BaseTestResult(status, "recorded")  # type: ignore[arg-type]
    result, captured = _live_run(monkeypatch, verdict)
    assert result.pr_number == 9
    assert result.base_test_checks == [f"base tests pass: {status} — recorded"]
    assert "labels_added" not in captured
