"""Baseline records. Facts only, never written by a model."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

BaselineSource = Literal["onboarding", "reconstructed"]


class BaselineFacts(BaseModel):
    """Repo facts at the start. ``None`` means not known; never shown as a fact."""

    languages: dict[str, int] = Field(default_factory=dict)  # ext -> source file count
    package_files: list[str] = Field(default_factory=list)
    ci_files: list[str] = Field(default_factory=list)
    has_ci: bool | None = None
    has_tests: bool | None = None
    has_readme: bool | None = None
    stage: str | None = None  # fresh | poc_ready | unknown, when classified
    open_issues: int | None = None  # not knowable for a reconstructed baseline


class ProjectBaseline(BaseModel):
    tenant_id: str
    project: str
    captured_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    source: BaselineSource
    head_sha: str | None = None
    facts: BaselineFacts
