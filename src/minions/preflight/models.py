"""Preflight domain models.

Three classes, all Pydantic:

* :class:`PreflightConfig` — per-project knobs (manifest schema).
* :class:`PreflightStepResult` — outcome of one step (install / typecheck
  / build / test / lint).
* :class:`PreflightReport` — full sweep outcome, ridden on the
  ``EngineerRunRecord`` as serialized JSON.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# Steps run in this order; the first failure of a required step aborts.
REQUIRED_STEPS: tuple[str, ...] = ("install", "typecheck", "build")
OPTIONAL_STEPS: tuple[str, ...] = ("test", "lint")
ALL_STEPS: tuple[str, ...] = REQUIRED_STEPS + OPTIONAL_STEPS


class NetworkPosture(StrEnum):
    DENY = "deny"
    ALLOW_INSTALL_ONLY = "allow_install_only"
    ALLOW = "allow"


class PreflightConfig(BaseModel):
    """Per-project preflight knobs.

    Empty command strings trigger autodetect (see ``preflight.autodetect``).
    ``enabled=False`` makes preflight a no-op — used for projects with no
    runnable build (e.g., pure-docs repos).
    """

    enabled: bool = True
    install: str = ""
    typecheck: str = ""
    build: str = ""
    test: str = ""
    lint: str = ""
    timeout_seconds: int = 600
    network: NetworkPosture = NetworkPosture.ALLOW_INSTALL_ONLY
    block_on_test_failure: bool = True

    @field_validator("timeout_seconds")
    @classmethod
    def _timeout_positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("timeout_seconds must be > 0")
        return v


class ProfileAdjustment(BaseModel):
    """One learned correction to a project's execution profile (#428).

    Recorded when a preflight step turns out to be inapplicable to the
    project — its tool is absent from the environment, the script it names
    does not exist, or the command cannot run for this stack. The step is
    dropped for the rest of the run and the adjustment is persisted per
    (tenant, project) so the next run's derived profile excludes the step
    too. Adjustments are always loud: they ride on the run record and are
    logged, never applied silently.
    """

    tenant_id: str | None = None
    project: str
    step: str
    command: str
    reason: str
    evidence: str = ""
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    def describe(self) -> str:
        """One-line human rendering for run records and logs."""
        return f"step '{self.step}' ({self.command}) dropped: {self.reason}"


class PreflightStepResult(BaseModel):
    """Outcome of a single preflight step."""

    step: Literal["install", "typecheck", "build", "test", "lint"]
    command: str
    exit_code: int
    stdout_tail: str = ""
    stderr_tail: str = ""
    duration_seconds: float = 0.0
    timed_out: bool = False
    ok: bool
    # Test-evidence fix (Dot #747 review): for the ``test`` step only,
    # the parsed per-test execution receipts from the machine-readable
    # reporter the runner attached to THIS step's actual execution
    # (``{passed, failed, skipped, errored, passed_ids, failed_ids,
    # skipped_ids, errored_ids}``). None when the step's shape could
    # not carry a reporter — no receipts, never invented ones.
    test_receipts: dict[str, Any] | None = None


class PreflightReport(BaseModel):
    """Full preflight outcome for one engineer attempt."""

    project: str
    commit_sha: str
    # Repair A round 4: True when the scratch copy was checked to be
    # ``commit_sha`` plus exactly the applied patches (Git compared every
    # tracked file); None when not checked.
    scratch_verified: bool | None = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    network_posture: NetworkPosture
    steps: list[PreflightStepResult] = Field(default_factory=list)
    # Steps dropped as inapplicable during this run (#428). Dropped steps
    # do not affect ``ok`` — they were never real gates for this project —
    # but they are always reported, never silent.
    adjustments: list[ProfileAdjustment] = Field(default_factory=list)
    ok: bool
    consultation_role: str | None = None
    consultation_response: str | None = None

    @property
    def failed_step(self) -> PreflightStepResult | None:
        for s in self.steps:
            if not s.ok:
                return s
        return None

    @property
    def total_duration_seconds(self) -> float:
        return sum(s.duration_seconds for s in self.steps)
