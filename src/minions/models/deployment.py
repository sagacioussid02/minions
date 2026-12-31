"""Deployment verification records.

A ``DeploymentRecord`` is the persistence row for one post-merge
verification pass. One row per (project, sha) pair; re-running the
verifier on the same sha updates the existing row in place rather
than creating a duplicate.

Lifecycle (see ``openspec/changes/post-deploy-verification/``):

    pending → checking → healthy
                     ↘ unhealthy   (probe failed; revert decision filed)
                     ↘ failed      (deploy target reported build failure)
                     ↘ abandoned   (target=none or no deploy found in window)
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, computed_field


class DeploymentStatus(StrEnum):
    PENDING = "pending"
    CHECKING = "checking"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    FAILED = "failed"
    ABANDONED = "abandoned"


class HealthCheckResult(BaseModel):
    """Outcome of one probe against the deployed site."""

    url: str
    kind: str  # "path" | "image" | other
    expected_status: int | list[int] = 200
    actual_status: int | None = None
    latency_ms: int | None = None
    error: str | None = None
    ok: bool
    # Set only by the tenant Sentry's safe client, from the probe's own TLS
    # handshake (openspec tenant-site-sentry D4).
    cert_not_after: datetime | None = None


class DeploymentRecord(BaseModel):
    """One post-merge verification pass for a single project sha."""

    id: UUID = Field(default_factory=uuid4)
    project: str
    pr_number: int | None = None
    merge_sha: str

    deploy_target: str  # "vercel" | "fly" | "render" | "none"
    target_deploy_id: str | None = None
    production_url: str | None = None

    detected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    verified_at: datetime | None = None

    status: DeploymentStatus = DeploymentStatus.PENDING
    health_check_results: list[HealthCheckResult] = Field(default_factory=list)

    revert_decision_id: str | None = None
    findings_md: str = ""

    @property
    def healthy_count(self) -> int:
        return sum(1 for r in self.health_check_results if r.ok)

    @property
    def failed_count(self) -> int:
        return sum(1 for r in self.health_check_results if not r.ok)


class ResolvedDeployment(BaseModel):
    """A deployment resolved for one specific commit.

    ``build_id`` is the deployed build identifier (e.g. the Vercel
    deployment id); ``commit_sha`` is the commit that build was made
    from. A probe of a production URL is *not* a resolved deployment:
    it has no build id and no commit, so it can never carry a receipt.
    """

    build_id: str | None = None
    commit_sha: str | None = None
    healthy: bool = False
    verification_result: str = "unknown"


class DeploymentReceipt(BaseModel):
    """Acceptance-grade receipt for one merge (crew-ships D8 / B4).

    The receipt ties a PR's *merge commit* to the deployed build made
    from exactly that commit. ``reviewed_head_sha`` and
    ``merge_commit_sha`` are separate fields on purpose: for squash /
    rebase merges the merge commit is a new SHA, not the reviewed head,
    and the receipt matches the merge commit, never the reviewed head.

    A run in which a human performed any step (merge, deploy, or
    verify) is a recovery test, not an acceptance pass — that is
    recorded here (``human_steps`` / ``classification``) so the
    close-out (task 11) can consume it without re-deriving it.
    """

    id: UUID = Field(default_factory=uuid4)
    project: str
    pr_number: int
    reviewed_head_sha: str
    merge_commit_sha: str
    # Deployed build identifier whose commit is the merge commit.
    deployed_build_id: str
    deployed_commit_sha: str
    verification_result: str
    # Human-performed steps, e.g. "merge", "deploy", "verify".
    human_steps: list[str] = Field(default_factory=list)
    issued_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    verified_at: datetime | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def classification(self) -> str:
        """``recovery_test`` if any step was human-performed, else ``acceptance``."""
        return "recovery_test" if self.human_steps else "acceptance"

    @property
    def is_acceptance_pass(self) -> bool:
        return (
            self.classification == "acceptance"
            and self.verification_result == "healthy"
            and self.deployed_commit_sha == self.merge_commit_sha
        )
