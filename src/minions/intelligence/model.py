"""Intelligence records (beta-project-intelligence I-2).

A :class:`Baseline` is one complete, immutable version of what the crew
knows about a project generation. Its :class:`Fact` rows and :class:`Score`
rows never change after they are written; a dispute is an append-only
adjudication applied in the next version.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

Disposition = Literal["verified", "partial", "failed"]
Classification = Literal["observed", "inferred", "recommendation", "contested", "unknown"]
FactKind = Literal["source_statement", "corroborated"]
ScoreState = Literal["scored", "unknown", "n/a"]


def _uuid_text(v: Any) -> str:
    return str(UUID(str(v)))


class Scoped(BaseModel):
    tenant_id: str
    project_id: str
    generation: int = Field(ge=1)

    _norm = field_validator("tenant_id", "project_id", mode="before")(_uuid_text)


class Baseline(Scoped):
    id: str = Field(default_factory=lambda: str(uuid4()))
    version: int = Field(ge=1)
    repo_sha: str | None = None
    operation_id: str | None = None
    input_fingerprint: str
    snapshot_project: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    disposition: Disposition
    disposition_reasons: list[str] = Field(default_factory=list)
    rubric_version: str | None = None
    coverage: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class Fact(Scoped):
    id: str = Field(default_factory=lambda: str(uuid4()))
    baseline_id: str
    domain: str
    subject: str
    value: Any = None
    classification: Classification
    kind: FactKind
    evidence_type: str
    locator: dict[str, Any] = Field(default_factory=dict)
    digest: str | None = None
    # The revision this fact was observed at: the pinned SHA for facts from
    # the checkout, the source's own revision or id for everything else.
    source_revision: str | None = None
    observed_at: datetime
    stale: bool = False
    sensitivity: Literal["normal", "restricted"] = "normal"

    @model_validator(mode="after")
    def _statement_is_not_observed(self) -> Fact:
        # A source statement records what a source says; only corroborated
        # evidence can make a fact "observed" (claims vs facts, I-1b).
        if self.kind == "source_statement" and self.classification == "observed":
            raise ValueError("a source statement is never an observed fact")
        return self


class Score(Scoped):
    baseline_id: str
    rubric_version: str
    dimension: str
    state: ScoreState
    score: int | None = Field(default=None, ge=0, le=4)
    rationale: str = ""
    coverage: dict[str, Any] = Field(default_factory=dict)
    supporting_fact_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _score_matches_state(self) -> Score:
        if (self.state == "scored") != (self.score is not None):
            raise ValueError("a scored dimension has a score; unknown and n/a have none")
        return self


class Current(Scoped):
    baseline_id: str
    version: int
    input_fingerprint: str
    updated_at: datetime | None = None


RefreshOutcome = Literal["in_flight", "written", "unchanged", "superseded", "skipped", "failed"]
FINAL_OUTCOMES: tuple[str, ...] = ("written", "unchanged", "superseded", "skipped", "failed")


class RefreshReceipt(Scoped):
    """One refresh attempt (company-knowledge K-2), its claim and its result.

    The attempt id is the receipt id. ``epoch`` only grows per scope: a claim
    holds while its epoch is the scope's highest and its lease is unexpired.
    The message is always redacted and bounded before it is stored."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    reason: str
    epoch: int = Field(ge=1)
    outcome: RefreshOutcome = "in_flight"
    reason_code: str | None = None
    message: str | None = None
    requested_sha: str | None = None
    observed_sha: str | None = None
    fingerprint: str | None = None
    roster_hash: str | None = None
    direction_revision: str | None = None
    baseline_id: str | None = None
    version: int | None = None
    started_at: datetime
    lease_expires_at: datetime
    finished_at: datetime | None = None
    due_at: datetime | None = None
    overdue: bool = False


__all__ = [
    "FINAL_OUTCOMES",
    "RefreshOutcome",
    "RefreshReceipt",
    "Baseline",
    "Classification",
    "Current",
    "Disposition",
    "Fact",
    "FactKind",
    "Score",
    "ScoreState",
]
