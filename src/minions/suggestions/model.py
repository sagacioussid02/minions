"""One suggestion, its parsing and its grounding check (leadership-kpis D4)."""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

WEEKLY = 7  # days between passes over one project
Outcome = Literal["none", "suggested", "dropped"]
ACCEPT = re.compile(r"^\s*(accept|yes|do it|go ahead|approved?)\b", re.IGNORECASE)


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="ignore")

    problem: str = Field(min_length=1, max_length=400)
    proposal: str = Field(min_length=1, max_length=400)
    why: str = Field(min_length=1, max_length=600)
    files: list[str] = Field(min_length=1, max_length=8)


class PassRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    tenant_id: str
    project: str
    ran_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    outcome: Outcome
    question_id: UUID | None = None
    reason: str | None = None


def parse_reply(text: str) -> Suggestion | None:
    """The model's JSON, or None for "nothing to suggest" and for anything
    unreadable (an unreadable reply is not a suggestion)."""
    body = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", body, re.DOTALL)
    if fenced:
        body = fenced.group(1).strip()
    if not body or body.lower() in ("null", "none", "{}"):
        return None
    try:
        data = json.loads(body)
        return Suggestion.model_validate(data) if isinstance(data, dict) and data else None
    except (ValueError, TypeError):
        return None


def missing_files(s: Suggestion, repo_paths: Collection[str]) -> list[str]:
    """Files the suggestion names that are not in the repo. Every one must exist."""
    return [f for f in s.files if f.strip().lstrip("./") not in repo_paths]


def question_text(s: Suggestion) -> str:
    return (
        f"Architecture suggestion. Problem: {s.problem} Proposal: {s.proposal} "
        'Reply "accept" and the crew plans it into an upcoming sprint, or "dismiss".'
    )


def is_accepted(answer: str | None) -> bool:
    return bool(answer and ACCEPT.match(answer))
