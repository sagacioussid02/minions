"""Per-project execution profiles (#428).

The preflight step list used to be assembled from exactly two sources —
the manifest's ``preflight:`` block over lockfile autodetect — and any
step in it could hard-block an engineer run, even when the step did not
belong to the project at all (a Go project dying on a step *named*
'typecheck', Sprint 0 of go-tally, Dec 16 2026). An execution profile is
the derived, per-project answer to "which gates actually apply here",
built at engineer-run start from, in priority order:

1. **The approved plan's declared gates** — what the owner actually
   approved (a ``gates`` payload on the plan/Decision, or a ``Gates:``
   line in the plan text naming backticked commands).
2. **The manifest's explicit ``preflight:`` fields** — the operator's
   standing declaration.
3. **The repo's CI workflows** — what CI itself runs is the project's
   own truth about its gates.
4. **Lockfile/manifest autodetect** — the existing heuristics.

On top of derivation sit **learned adjustments**: steps a previous run
found inapplicable to this project (tool absent, script missing) are
excluded at derivation time when the derived command still matches the
recorded one. If the command has changed since — the plan or manifest
now declares something different — the exclusion no longer applies and
the step is tried again: the profile heals itself instead of fossilising
one bad night into a permanent blind spot.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml
from pydantic import BaseModel, Field

from minions.preflight.adjustments_store import ProfileAdjustmentStore
from minions.preflight.autodetect import autodetect
from minions.preflight.models import ALL_STEPS, PreflightConfig, ProfileAdjustment

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

StepSource = Literal["plan", "manifest", "ci", "autodetect"]


class ProfileStep(BaseModel):
    step: str
    command: str
    source: StepSource


class ExecutionProfile(BaseModel):
    """The gate steps that apply to one project, and where each came from."""

    project: str
    tenant_id: str | None = None
    enabled: bool = True
    steps: list[ProfileStep] = Field(default_factory=list)
    # Adjustments applied at derivation: steps excluded because a prior
    # run learned they are inapplicable to this project. Surfaced on the
    # run record so the exclusion is visible, never silent.
    adjustments: list[ProfileAdjustment] = Field(default_factory=list)

    def commands(self) -> dict[str, str]:
        return {s.step: s.command for s in self.steps}

    def to_config(self, base: PreflightConfig) -> PreflightConfig:
        """A runnable config: this profile's steps, ``base``'s policy knobs."""
        cmds = self.commands()
        return PreflightConfig(
            enabled=self.enabled,
            install=cmds.get("install", ""),
            typecheck=cmds.get("typecheck", ""),
            build=cmds.get("build", ""),
            test=cmds.get("test", ""),
            lint=cmds.get("lint", ""),
            timeout_seconds=base.timeout_seconds,
            network=base.network,
            block_on_test_failure=base.block_on_test_failure,
        )


# ---------------------------------------------------------------------------
# Command → step classification.
# ---------------------------------------------------------------------------


def step_for_command(command: str) -> str | None:
    """Which preflight step a shell command belongs to, or None.

    Order matters: ``ruff check src tests`` is lint, not test;
    ``go vet`` is the typecheck slot, not a build.
    """
    c = command.lower()
    if any(k in c for k in ("typecheck", "tsc", "mypy", "pyright", "go vet", "cargo check")):
        return "typecheck"
    if any(k in c for k in ("install", "mod download", "uv sync", "poetry install", "cargo fetch")):
        return "install"
    if any(k in c for k in ("lint", "ruff check", "clippy", "eslint", "flake8", "golangci")):
        return "lint"
    if re.search(r"\bbuild\b", c) or "compile" in c:
        return "build"
    if "pytest" in c or "vitest" in c or "jest" in c or re.search(r"\btests?\b", c):
        return "test"
    return None


# ---------------------------------------------------------------------------
# Source 1: the approved plan's declared gates.
# ---------------------------------------------------------------------------

_BACKTICK_RE = re.compile(r"`([^`]+)`")
_GATES_HEADING_RE = re.compile(r"^#{1,6}\s*gates?\b", re.IGNORECASE)
_HEADING_RE = re.compile(r"^#{1,6}\s")
_GATES_LINE_RE = re.compile(r"\bgates?\s*[:\-]", re.IGNORECASE)


def _gates_from_payload(payload: object) -> dict[str, str]:
    """Normalise a structured ``gates`` payload into {step: command}."""
    out: dict[str, str] = {}
    if isinstance(payload, dict):
        for key, value in payload.items():
            if isinstance(value, str) and value.strip():
                step = key if key in ALL_STEPS else step_for_command(value)
                if step:
                    out[step] = value.strip()
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        step = step_for_command(item)
                        if step:
                            out[step] = item.strip()
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, str):
                step = step_for_command(item)
                if step:
                    out[step] = item.strip()
            elif isinstance(item, dict):
                step = item.get("step")
                command = item.get("command")
                if isinstance(command, str) and command.strip():
                    resolved = step if step in ALL_STEPS else step_for_command(command)
                    if resolved:
                        out[resolved] = command.strip()
    return out


def declared_gates(decision: Decision | None) -> dict[str, str]:
    """Gates the approved plan declares, or {} when it declares none.

    Two carriers, structured first: a ``gates`` payload on the structured
    plan (or on the Decision itself — both models allow extra keys), then
    the rendered plan text: a ``Gates:`` line or a ``## Gates`` section
    naming commands in backticks, e.g. "Gates: `go vet ./...` and
    `go test ./...`".
    """
    if decision is None:
        return {}
    for carrier in (getattr(decision, "structured_plan", None), decision):
        payload = getattr(carrier, "gates", None)
        gates = _gates_from_payload(payload)
        if gates:
            return gates
    text = decision.diff_or_plan or ""
    out: dict[str, str] = {}
    in_gates_section = False
    for line in text.splitlines():
        if _HEADING_RE.match(line):
            in_gates_section = bool(_GATES_HEADING_RE.match(line))
            continue
        if in_gates_section or _GATES_LINE_RE.search(line):
            for command in _BACKTICK_RE.findall(line):
                step = step_for_command(command)
                if step:
                    out[step] = command.strip()
    return out


# ---------------------------------------------------------------------------
# Source 3: the repo's CI workflows.
# ---------------------------------------------------------------------------


def ci_commands(repo_root: Path) -> dict[str, str]:
    """Gate commands the project's own CI workflows run.

    Reads ``.github/workflows/*.yml|yaml``, walks jobs → steps → ``run:``
    and classifies each single-line command. Multi-line scripts and
    commands using GitHub expressions are skipped — too easy to misread;
    a step CI runs that we cannot classify simply doesn't contribute.
    First command per step wins (workflow order, then file order).
    """
    workflows = repo_root / ".github" / "workflows"
    if not workflows.is_dir():
        return {}
    out: dict[str, str] = {}
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        try:
            doc = yaml.safe_load(path.read_text())
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(doc, dict):
            continue
        jobs = doc.get("jobs")
        if not isinstance(jobs, dict):
            continue
        for job in jobs.values():
            if not isinstance(job, dict):
                continue
            steps = job.get("steps")
            if not isinstance(steps, list):
                continue
            for step_def in steps:
                if not isinstance(step_def, dict):
                    continue
                run = step_def.get("run")
                if not isinstance(run, str):
                    continue
                command = run.strip()
                if not command or "\n" in command or "${{" in command:
                    continue
                step = step_for_command(command)
                if step and step not in out:
                    out[step] = command
    return out


# ---------------------------------------------------------------------------
# Derivation.
# ---------------------------------------------------------------------------


def derive_profile(
    *,
    manifest: Manifest,
    repo_root: Path,
    decision: Decision | None = None,
    store: ProfileAdjustmentStore | None = None,
) -> ExecutionProfile:
    """Derive the execution profile for one project at run start."""
    manifest_config = manifest.preflight
    project = manifest.name
    tenant_id = getattr(manifest, "tenant_id", None)
    if not manifest_config.enabled:
        return ExecutionProfile(project=project, tenant_id=tenant_id, enabled=False)

    auto = autodetect(repo_root)
    merged: dict[str, tuple[str, StepSource]] = {}
    for step in ALL_STEPS:
        manifest_cmd = getattr(manifest_config, step)
        auto_cmd = getattr(auto, step)
        if manifest_cmd:
            merged[step] = (manifest_cmd, "manifest")
        elif auto_cmd:
            merged[step] = (auto_cmd, "autodetect")

    for step, command in ci_commands(repo_root).items():
        current = merged.get(step)
        if current is None or current[1] == "autodetect":
            merged[step] = (command, "ci")

    for step, command in declared_gates(decision).items():
        merged[step] = (command, "plan")

    applied: list[ProfileAdjustment] = []
    if store is not None:
        for adjustment in store.list_for(tenant_id, project):
            current = merged.get(adjustment.step)
            if current is not None and current[0] == adjustment.command:
                del merged[adjustment.step]
                applied.append(adjustment)
                logger.warning(
                    "PROFILE ADJUSTMENT applied for %s (learned %s): %s",
                    project,
                    adjustment.recorded_at.date().isoformat(),
                    adjustment.describe(),
                )

    return ExecutionProfile(
        project=project,
        tenant_id=tenant_id,
        enabled=True,
        steps=[
            ProfileStep(step=step, command=merged[step][0], source=merged[step][1])
            for step in ALL_STEPS
            if step in merged
        ],
        adjustments=applied,
    )


__all__ = [
    "ExecutionProfile",
    "ProfileStep",
    "ci_commands",
    "declared_gates",
    "derive_profile",
    "step_for_command",
]
