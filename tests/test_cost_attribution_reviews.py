"""#166: the post-PR review crews log their cost under the project."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import crewai
import pytest

from minions.cost import get_attribution


class _FakeCrew:
    seen: list[dict[str, str]] = []

    def __init__(self, **_: Any) -> None:
        pass

    def kickoff(self) -> str:
        _FakeCrew.seen.append(dict(get_attribution()))
        return "LGTM — **APPROVE**"


class _FakeTask:
    def __init__(self, **_: Any) -> None:
        pass


def test_ttl_review_cost_is_attributed_to_the_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from minions.crews import engineer
    from minions.crews.engineer import EngineerOutput, _run_ttl_review
    from minions.models.decision import Decision, DecisionType
    from minions.models.manifest import Manifest

    monkeypatch.setattr(crewai, "Crew", _FakeCrew)
    monkeypatch.setattr(crewai, "Task", _FakeTask)
    monkeypatch.setattr("minions.crews.factory.make_crewai_agent", lambda *a, **k: object())

    class _Named:
        label = "Ada"

    monkeypatch.setattr(engineer, "build_named_agent", lambda *a, **k: _Named())
    _FakeCrew.seen = []

    manifest = Manifest.model_validate(
        {
            "name": "hello-minions",
            "description": "t",
            "source": {"kind": "local", "path": str(tmp_path), "default_branch": "main"},
            "weekly_budget_usd": 1,
            "monthly_budget_usd": 4,
            "owner": "o@example.com",
            "tenant_id": "tenant-a",
        }
    )
    decision = Decision(
        project="hello-minions",
        type=DecisionType.FEATURE,
        summary="s",
        rationale="r",
        risk="low",
        proposer_role="product_owner",
        proposer_agent_id="product_owner@hello-minions",
    )
    out = EngineerOutput(pr_title="t", pr_body="b", files=[])

    _run_ttl_review(decision, manifest, out, [], "https://x/pull/4", "key")

    assert _FakeCrew.seen == [
        {
            "project": "hello-minions",
            "decision_id": str(decision.id),
            "role": "tech_team_lead",
            "tenant_id": "tenant-a",
        }
    ]
    # Cleared afterwards, so nothing later inherits it.
    assert get_attribution()["project"] == ""
