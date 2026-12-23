"""Summary records."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

Area = Literal["behaviour", "tests", "ci", "docs", "deps", "security", "config"]
Writer = Literal["model", "fallback"]


class SummaryPoint(BaseModel):
    text: str
    prs: list[int]
    area: Area


class ProgressSummary(BaseModel):
    tenant_id: str
    project: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    through_merged_at: datetime | None = None
    functional: list[SummaryPoint] = Field(default_factory=list)
    non_functional: list[SummaryPoint] = Field(default_factory=list)
    writer: Writer = "fallback"
    # Actual spend is in the cost ledger (the call is attributed to the
    # project); this stays 0 rather than storing an estimate as a fact.
    cost_usd: float = 0.0
