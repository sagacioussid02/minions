"""The close pass calls each stage sweep with arguments it takes (Dec 27:
the steer sweep raised TypeError on every terminal visit)."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from typing import Any

import pytest

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.scheduled import execute_approved as ea
from minions.scheduled import sprint_close
from minions.sprint_audit.close_pass import CloseContext
from minions.sprints.window import SprintWindow

NOW = datetime(2026, 12, 27, 3, 0, tzinfo=UTC)


class _Store:
    def __init__(self, d: Decision) -> None:
        self.d = d

    def list_all(self) -> list[Decision]:
        return [self.d]

    def get(self, _id: Any) -> Decision:
        return self.d


@pytest.mark.parametrize(
    ("stage", "sweep"),
    [("floor", "_evaluate_sprint_floors"), ("steer", "_steer_in_window_sprints")],
)
def test_each_sweep_stage_binds_to_its_real_signature(
    monkeypatch: pytest.MonkeyPatch, stage: str, sweep: str
) -> None:
    real = getattr(ea, sweep)
    calls: list[dict[str, Any]] = []

    def spy(**kwargs: Any) -> int:
        inspect.signature(real).bind(**kwargs)  # raises TypeError like the real call
        calls.append(kwargs)
        return 0

    spy.__signature__ = inspect.signature(real)  # type: ignore[attr-defined]
    monkeypatch.setattr(ea, sweep, spy)
    monkeypatch.delenv("MINIONS_DATABASE_URL", raising=False)
    d = Decision(
        project="demo", type=DecisionType.FEATURE, summary="s", rationale="r",
        proposer_role="manager", proposer_agent_id="manager@demo",
        status=DecisionStatus.EXECUTED, sprint_number=1, tenant_id="t1", created_at=NOW,
    )  # fmt: skip
    deps = sprint_close.build_close_deps(
        store=_Store(d),
        task_store=object(),
        engineer_runs_store=object(),
        manifests_by_key={},
        open_github_client=lambda _m: None,
    )
    ctx = CloseContext(
        decision=d,
        window=SprintWindow(start=NOW, end=NOW),
        phase="terminal",
        visit="end",
        now=NOW,
        claim=None,  # type: ignore[arg-type]
    )
    result = deps.stages[stage](ctx)
    # PR-D3 (a): a sweep that wrote NO records (this spy writes nothing
    # and no floor record exists for the sprint) is missing records —
    # it no longer reads as an evaluated/completed stage.
    assert result.outcome == "unverified"
    assert "missing" in result.reason
    assert len(calls) == 1
