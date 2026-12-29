"""Execution-profile derivation (#428).

The profile is derived, never hard-coded: the approved plan's declared
gates win, then the manifest, then the repo's CI workflows, then
autodetect — and steps a previous run learned are inapplicable are
excluded when the derived command still matches the recorded one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from minions.models.decision import Decision, DecisionType
from minions.models.sprint_plan import StructuredSprintPlan
from minions.preflight.adjustments_store import ProfileAdjustmentStore
from minions.preflight.models import PreflightConfig, ProfileAdjustment
from minions.preflight.profile import ci_commands, declared_gates, derive_profile


def _manifest(overrides: dict[str, Any] | None = None, *, name: str = "Demo") -> Any:
    o = overrides or {}
    return type(
        "_M",
        (),
        {"name": name, "tenant_id": None, "preflight": PreflightConfig(**o)},
    )()


def _decision(**kwargs: Any) -> Decision:
    base: dict[str, Any] = {
        "project": "Demo",
        "type": DecisionType.FEATURE,
        "summary": "x",
        "rationale": "y",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@Demo",
    }
    base.update(kwargs)
    return Decision(**base)


def _go_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "go-repo"
    repo.mkdir()
    (repo / "go.mod").write_text("module example.com/x\n\ngo 1.22\n")
    (repo / "main.go").write_text("package main\n\nfunc main() {}\n")
    return repo


def _ts_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "ts-repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps(
            {
                "name": "x",
                "scripts": {"typecheck": "tsc --noEmit", "test": "vitest run"},
            }
        )
    )
    (repo / "package-lock.json").write_text("{}")
    (repo / "tsconfig.json").write_text("{}")
    return repo


def _py_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "py-repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "x"\n\n[tool.ruff]\nline-length = 100\n\n[tool.mypy]\nstrict = true\n'
    )
    return repo


# ---------------------------------------------------------------------------
# Derivation per stack.
# ---------------------------------------------------------------------------


def test_go_profile_uses_go_commands(tmp_path: Path) -> None:
    profile = derive_profile(manifest=_manifest(), repo_root=_go_repo(tmp_path))
    cmds = profile.commands()
    # The step NAMED typecheck carries `go vet` — a Go project never gets
    # an npm-style typecheck command (go-tally Sprint 0, #428).
    assert cmds["typecheck"] == "go vet ./..."
    assert cmds["build"] == "go build ./..."
    assert cmds["test"] == "go test ./..."
    assert all(s.source == "autodetect" for s in profile.steps)


def test_ts_profile_uses_package_scripts(tmp_path: Path) -> None:
    profile = derive_profile(manifest=_manifest(), repo_root=_ts_repo(tmp_path))
    cmds = profile.commands()
    assert cmds["typecheck"] == "npm run typecheck"
    assert cmds["test"] == "npm test"
    # No build script in package.json → no build step is invented.
    assert "build" not in cmds


def test_python_profile_uses_configured_tools(tmp_path: Path) -> None:
    profile = derive_profile(manifest=_manifest(), repo_root=_py_repo(tmp_path))
    cmds = profile.commands()
    assert cmds["test"] == "pytest -q"
    assert cmds["lint"].startswith("ruff check")
    assert cmds["typecheck"] == "mypy src"


def test_manifest_explicit_fields_beat_autodetect(tmp_path: Path) -> None:
    profile = derive_profile(
        manifest=_manifest({"test": "make test"}),
        repo_root=_go_repo(tmp_path),
    )
    test_step = next(s for s in profile.steps if s.step == "test")
    assert test_step.command == "make test"
    assert test_step.source == "manifest"


def test_disabled_preflight_yields_empty_profile(tmp_path: Path) -> None:
    profile = derive_profile(
        manifest=_manifest({"enabled": False}),
        repo_root=_go_repo(tmp_path),
    )
    assert profile.enabled is False
    assert profile.steps == []


# ---------------------------------------------------------------------------
# CI workflows as a source.
# ---------------------------------------------------------------------------


def test_ci_commands_classifies_run_steps(tmp_path: Path) -> None:
    repo = _go_repo(tmp_path)
    workflows = repo / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(
        "name: CI\n"
        "on: [push]\n"
        "jobs:\n"
        "  check:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - run: go vet -tags ci ./...\n"
        "      - run: go test ./...\n"
    )
    cmds = ci_commands(repo)
    assert cmds["typecheck"] == "go vet -tags ci ./..."
    assert cmds["test"] == "go test ./..."


def test_ci_overrides_autodetect_but_not_manifest(tmp_path: Path) -> None:
    repo = _go_repo(tmp_path)
    workflows = repo / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(
        "jobs:\n  check:\n    steps:\n      - run: go vet -tags ci ./...\n"
    )
    profile = derive_profile(manifest=_manifest(), repo_root=repo)
    vet = next(s for s in profile.steps if s.step == "typecheck")
    assert vet.command == "go vet -tags ci ./..."
    assert vet.source == "ci"

    profile2 = derive_profile(
        manifest=_manifest({"typecheck": "go vet -race ./..."}),
        repo_root=repo,
    )
    vet2 = next(s for s in profile2.steps if s.step == "typecheck")
    assert vet2.command == "go vet -race ./..."
    assert vet2.source == "manifest"


# ---------------------------------------------------------------------------
# Declared gates from the approved plan — highest priority.
# ---------------------------------------------------------------------------


def test_declared_gates_from_plan_text() -> None:
    decision = _decision(
        diff_or_plan=("Some plan.\n\nGates: `go vet ./...` and `go test ./...` must pass.\n")
    )
    gates = declared_gates(decision)
    assert gates == {"typecheck": "go vet ./...", "test": "go test ./..."}


def test_declared_gates_from_structured_payload() -> None:
    plan = StructuredSprintPlan(
        goal="g",
        gates={"test": "go test ./...", "typecheck": "go vet ./..."},
    )
    decision = _decision(structured_plan=plan)
    gates = declared_gates(decision)
    assert gates["test"] == "go test ./..."
    assert gates["typecheck"] == "go vet ./..."


def test_declared_gates_win_over_repo_signals(tmp_path: Path) -> None:
    # A TS-shaped repo whose approved plan declares Go gates: the plan is
    # the contract the owner approved, so it wins.
    decision = _decision(diff_or_plan="Gates: `go vet ./...` and `go test ./...`")
    profile = derive_profile(
        manifest=_manifest(),
        repo_root=_ts_repo(tmp_path),
        decision=decision,
    )
    cmds = profile.commands()
    assert cmds["typecheck"] == "go vet ./..."
    assert cmds["test"] == "go test ./..."
    sources = {s.step: s.source for s in profile.steps}
    assert sources["typecheck"] == "plan"
    assert sources["test"] == "plan"


def test_no_declared_gates_anywhere(tmp_path: Path) -> None:
    assert declared_gates(None) == {}
    assert declared_gates(_decision(diff_or_plan="No gates mentioned.")) == {}


# ---------------------------------------------------------------------------
# Learned adjustments at derivation time.
# ---------------------------------------------------------------------------


def test_recorded_adjustment_excludes_matching_step(tmp_path: Path) -> None:
    store = ProfileAdjustmentStore(tmp_path / "adj.json")
    store.record(
        ProfileAdjustment(
            tenant_id=None,
            project="Demo",
            step="typecheck",
            command="go vet ./...",
            reason="tool 'go' is not available in this environment",
        )
    )
    profile = derive_profile(
        manifest=_manifest(),
        repo_root=_go_repo(tmp_path),
        store=store,
    )
    assert "typecheck" not in profile.commands()
    assert [a.step for a in profile.adjustments] == ["typecheck"]
    # The rest of the profile is untouched.
    assert profile.commands()["test"] == "go test ./..."


def test_adjustment_does_not_exclude_a_changed_command(tmp_path: Path) -> None:
    # The plan now declares a different typecheck command than the one
    # learned inapplicable: the exclusion must not fossilise — the new
    # command gets tried.
    store = ProfileAdjustmentStore(tmp_path / "adj.json")
    store.record(
        ProfileAdjustment(
            tenant_id=None,
            project="Demo",
            step="typecheck",
            command="npm run typecheck",
            reason="script 'typecheck' is not defined for this project",
        )
    )
    decision = _decision(diff_or_plan="Gates: `go vet ./...`")
    profile = derive_profile(
        manifest=_manifest(),
        repo_root=_go_repo(tmp_path),
        decision=decision,
        store=store,
    )
    assert profile.commands()["typecheck"] == "go vet ./..."
    assert profile.adjustments == []


def test_store_record_dedupes(tmp_path: Path) -> None:
    store = ProfileAdjustmentStore(tmp_path / "adj.json")
    adj = ProfileAdjustment(
        tenant_id=None,
        project="Demo",
        step="build",
        command="make build",
        reason="tool 'make' is not available in this environment",
    )
    assert store.record(adj) is True
    assert store.record(adj) is False
    assert len(store.list_for(None, "Demo")) == 1
    # Tenant scoping: another tenant's list is empty.
    assert store.list_for("other-tenant", "Demo") == []
