"""Self-adjustment + pre-push gate correction loop (#428).

Two behaviours under test:

* A preflight step that is inapplicable to the project (tool absent,
  script missing) is dropped and recorded as a profile adjustment —
  loudly, on the report — instead of blocking the run. A step that runs
  and reports real errors still blocks.
* The engineer gate validates the change set BEFORE any push, feeds gate
  output back for up to two correction attempts, and fails loudly (with
  the gate output in the result) when the set stays red — no branch, no
  PR.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from minions.crews.engineer import (
    EngineerOutput,
    FilePatch,
    _run_preflight_gate,
    run_engineer_crew,
)
from minions.github.client import GitHubClient
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest
from minions.preflight.adjustments_store import ProfileAdjustmentStore
from minions.preflight.models import (
    NetworkPosture,
    PreflightConfig,
    PreflightReport,
    PreflightStepResult,
    ProfileAdjustment,
)
from minions.preflight.runner import run_preflight

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Runner-level: inapplicable steps adjust the profile, genuine ones block.
# ---------------------------------------------------------------------------


def _manifest(overrides: dict[str, Any] | None = None) -> Any:
    o = overrides or {}
    return type(
        "_M",
        (),
        {"name": "Demo", "tenant_id": None, "preflight": PreflightConfig(**o)},
    )()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# x\n")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return repo


def _stub_tool(tmp_path: Path, name: str, body: str) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    tool = bindir / name
    tool.write_text(f"#!/bin/sh\n{body}\n")
    tool.chmod(0o755)
    return bindir


def test_missing_tool_step_is_dropped_not_blocking(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    manifest = _manifest({"typecheck": "no-such-tool-428 vet ./...", "test": "true"})
    report = run_preflight(patches=[], manifest=manifest, repo_clone=repo)
    assert report.ok is True
    assert [s.step for s in report.steps] == ["test"]
    assert len(report.adjustments) == 1
    adj = report.adjustments[0]
    assert adj.step == "typecheck"
    assert adj.command == "no-such-tool-428 vet ./..."
    assert "no-such-tool-428" in adj.reason
    assert "not available" in adj.reason


def test_missing_script_step_is_dropped_not_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path)
    bindir = _stub_tool(
        tmp_path,
        "npm",
        "echo 'npm error Missing script: \"typecheck\"' >&2\nexit 1",
    )
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    manifest = _manifest({"typecheck": "npm run typecheck", "test": "true"})
    report = run_preflight(patches=[], manifest=manifest, repo_clone=repo)
    assert report.ok is True
    assert len(report.adjustments) == 1
    assert report.adjustments[0].step == "typecheck"
    assert "not defined" in report.adjustments[0].reason


def test_command_not_found_exit_is_dropped_not_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path)
    bindir = _stub_tool(
        tmp_path,
        "flakytool",
        "echo 'flakytool: command not found' >&2\nexit 127",
    )
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    manifest = _manifest({"typecheck": "flakytool check", "test": "true"})
    report = run_preflight(patches=[], manifest=manifest, repo_clone=repo)
    assert report.ok is True
    assert len(report.adjustments) == 1
    assert "command not found" in report.adjustments[0].reason


def test_genuine_gate_failure_still_blocks(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    manifest = _manifest({"build": "false", "test": "true"})
    report = run_preflight(patches=[], manifest=manifest, repo_clone=repo)
    assert report.ok is False
    assert report.adjustments == []
    assert report.failed_step is not None
    assert report.failed_step.step == "build"


def test_unusable_unshare_falls_back_instead_of_blocking_every_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Restricted containers and many CI runners ship an `unshare` binary
    # that cannot create a namespace ("Operation not permitted"). A step
    # wrapped in it never runs — the wrapper exits 1 with its own error,
    # indistinguishable from a genuine gate failure. The sandbox must
    # detect that and fall back, in any environment: this stub makes the
    # condition deterministic everywhere.
    repo = _init_repo(tmp_path)
    bindir = _stub_tool(
        tmp_path,
        "unshare",
        "echo 'unshare: unshare failed: Operation not permitted' >&2\nexit 1",
    )
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    manifest = _manifest({"test": "true"})
    report = run_preflight(patches=[], manifest=manifest, repo_clone=repo)
    assert report.ok is True
    assert [s.step for s in report.steps] == ["test"]
    # The fallback must not mask real failures either.
    manifest = _manifest({"build": "false", "test": "true"})
    report = run_preflight(patches=[], manifest=manifest, repo_clone=repo)
    assert report.ok is False
    assert report.failed_step is not None
    assert report.failed_step.step == "build"


# ---------------------------------------------------------------------------
# Gate-level: correction loop, loud failure, persistence.
# ---------------------------------------------------------------------------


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


def _report(*, ok: bool, tail: str = "", adjustments: list | None = None) -> PreflightReport:
    return PreflightReport(
        project="Demo",
        commit_sha="abc",
        network_posture=NetworkPosture.ALLOW,
        ok=ok,
        steps=[
            PreflightStepResult(
                step="build",
                command="make build",
                exit_code=0 if ok else 1,
                stderr_tail=tail,
                ok=ok,
            )
        ],
        adjustments=adjustments or [],
    )


def _github() -> Any:
    return SimpleNamespace(
        get_repo=lambda: SimpleNamespace(default_branch="main"),
    )


def _patch_gate_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reports: list[PreflightReport],
    llm_outputs: list[EngineerOutput] | None = None,
) -> dict[str, int]:
    calls = {"preflight": 0, "llm": 0}
    queue = list(reports)

    def fake_preflight(**_kw: Any) -> PreflightReport:
        calls["preflight"] += 1
        return queue.pop(0) if queue else reports[-1]

    outputs = list(llm_outputs or [])

    def fake_llm(*_args: Any, **_kw: Any) -> EngineerOutput:
        calls["llm"] += 1
        if outputs:
            return outputs.pop(0)
        return EngineerOutput(
            pr_title="fix: retry",
            pr_body="retry",
            files=[FilePatch(path="x.md", content="hi", operation="create")],
        )

    monkeypatch.setattr(
        "minions.working_tree.resolve_working_tree",
        lambda manifest, cache_dir=None, **_kw: tmp_path,
        raising=False,
    )
    monkeypatch.setattr("minions.preflight.runner.run_preflight", fake_preflight)
    monkeypatch.setattr("minions.crews.engineer._run_engineer_llm", fake_llm)
    return calls


def _gate_kwargs(tmp_path: Path) -> dict[str, Any]:
    return {
        "decision": _decision(),
        "manifest": load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        "github": _github(),
        "api_key": "k",
        "eng_min": None,
        "allowed_files": [FilePatch(path="x.md", content="hi", operation="create")],
        "task": None,
        "retry_attempt": 0,
        "adjustment_store": ProfileAdjustmentStore(tmp_path / "adj.json"),
    }


def test_gate_correction_succeeds_on_second_attempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _patch_gate_env(
        monkeypatch,
        tmp_path,
        reports=[
            _report(ok=False, tail="first failure"),
            _report(ok=False, tail="second failure"),
            _report(ok=True),
        ],
    )
    files, state, skip = _run_preflight_gate(**_gate_kwargs(tmp_path))
    assert skip is None
    assert state["ok"] is True
    assert state["retries"] == 2
    assert calls == {"preflight": 3, "llm": 2}


def test_gate_fails_loudly_with_gate_output_after_corrections(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _patch_gate_env(
        monkeypatch,
        tmp_path,
        reports=[_report(ok=False, tail="boom: type error in x.ts")],
    )
    files, state, skip = _run_preflight_gate(**_gate_kwargs(tmp_path))
    assert skip is not None
    assert "preflight failed" in skip
    assert "after 2 correction attempts" in skip
    # The gate output itself is in the failure — not just a step name.
    assert "boom: type error in x.ts" in skip
    assert state["ok"] is False
    assert state["retries"] == 2
    assert calls == {"preflight": 3, "llm": 2}


def test_gate_persists_adjustments_from_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    adjustment = ProfileAdjustment(
        tenant_id=None,
        project="Demo",
        step="typecheck",
        command="go vet ./...",
        reason="tool 'go' is not available in this environment",
    )
    _patch_gate_env(
        monkeypatch,
        tmp_path,
        reports=[_report(ok=True, adjustments=[adjustment])],
    )
    kwargs = _gate_kwargs(tmp_path)
    files, state, skip = _run_preflight_gate(**kwargs)
    assert skip is None
    store: ProfileAdjustmentStore = kwargs["adjustment_store"]  # type: ignore[assignment]
    recorded = store.list_for(None, "Demo")
    assert len(recorded) == 1
    assert recorded[0].step == "typecheck"
    assert state["adjustments"] == [adjustment.describe()]


# ---------------------------------------------------------------------------
# Crew-level: a red change set never reaches GitHub writes.
# ---------------------------------------------------------------------------


def test_red_change_set_opens_no_branch_and_no_pr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        routes.append((req.method, req.url.path))
        path = req.url.path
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
        return httpx.Response(500, json={"message": "unexpected route"})

    monkeypatch.setattr(
        "minions.working_tree.resolve_working_tree",
        lambda manifest, cache_dir=None, **_kw: tmp_path,
        raising=False,
    )
    monkeypatch.setattr(
        "minions.preflight.runner.run_preflight",
        lambda **_kw: _report(ok=False, tail="boom: does not compile"),
    )
    client = GitHubClient(token="x", repo="org/repo", transport=httpx.MockTransport(handler))
    override = EngineerOutput(
        pr_title="feat: x",
        pr_body="x",
        files=[FilePatch(path="x.md", content="hi", operation="create")],
    )
    result = run_engineer_crew(
        _decision(),
        load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=client,
        dry_run=False,
        api_key=None,
        output_override=override,
    )
    assert result.skipped is True
    assert result.skip_reason is not None and "preflight failed" in result.skip_reason
    assert result.pr_url is None
    writes = [r for r in routes if r[0] in {"POST", "PUT", "PATCH", "DELETE"}]
    assert writes == []


def test_json_round_trip_of_report_with_adjustments() -> None:
    # The report rides on run records as serialized JSON; adjustments must
    # survive the round trip.
    report = _report(
        ok=True,
        adjustments=[
            ProfileAdjustment(
                tenant_id=None,
                project="Demo",
                step="lint",
                command="ruff check src",
                reason="tool 'ruff' is not available in this environment",
            )
        ],
    )
    restored = PreflightReport.model_validate_json(report.model_dump_json())
    assert len(restored.adjustments) == 1
    assert restored.adjustments[0].step == "lint"
    # Silence the unused-import lint for json in case of future edits.
    assert json.dumps({}) == "{}"
