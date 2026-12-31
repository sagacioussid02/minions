"""Regression tests for issue #199: proposal content and identity.

The owner saw a Sprint 2 proposal that read like Sprint 1 and quoted 2025
dates. Two fixes are covered here:

* A stored proposal's content is immutable: a later re-save (approval,
  execution, sync) may change status and bookkeeping, never the plan.
* The planning crew is told which sprint it is planning and today's date,
  so the text it writes carries the right identity.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from minions.approval import store_postgres
from minions.approval.store import IMMUTABLE_PROPOSAL_FIELDS, DecisionStore
from minions.crews import planning
from minions.crews.planning import _sprint_context_block, run_planning_crew
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _decision(**overrides: Any) -> Decision:
    base: dict[str, Any] = {
        "project": "demo-site",
        "type": DecisionType.FEATURE,
        "summary": "Sprint 2 proposal for demo-site",
        "rationale": "r",
        "diff_or_plan": "Sprint 2 plan text",
        "risk": "low",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@demo-site",
        "sprint_number": 2,
    }
    base.update(overrides)
    return Decision(**base)


# ---- JSON store ---------------------------------------------------------------


def test_resave_cannot_replace_a_stored_plan(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    original = _decision()
    store.save(original)

    rewritten = original.model_copy(
        update={
            "summary": "Sprint 1 proposal for demo-site",
            "diff_or_plan": "Sprint 1 plan text",
            "sprint_number": 1,
            "status": DecisionStatus.EXECUTED,
            "pr_url": "https://github.com/o/r/pull/2",
        }
    )
    store.save(rewritten)

    stored = store.get(original.id)
    assert stored is not None
    assert stored.summary == "Sprint 2 proposal for demo-site"
    assert stored.diff_or_plan == "Sprint 2 plan text"
    assert stored.sprint_number == 2
    # Bookkeeping still moves forward.
    assert stored.status is DecisionStatus.EXECUTED
    assert stored.pr_url == "https://github.com/o/r/pull/2"


def test_an_unset_sprint_number_can_be_filled_once(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    original = _decision(sprint_number=None)
    store.save(original)

    store.save(original.model_copy(update={"sprint_number": 4}))
    store.save(original.model_copy(update={"sprint_number": 9}))

    stored = store.get(original.id)
    assert stored is not None
    assert stored.sprint_number == 4


def test_frozen_fields_cover_what_the_owner_reads() -> None:
    assert set(IMMUTABLE_PROPOSAL_FIELDS) == {
        "summary",
        "diff_or_plan",
        "structured_plan",
        "sprint_number",
        "rationale",  # #328: the board shows it as the proposal's note
    }


# ---- Postgres store -----------------------------------------------------------


class _Cursor:
    def __init__(self, calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        self.calls = calls

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((sql, params))


class _Conn:
    def __init__(self, calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        self.calls = calls

    def cursor(self) -> _Cursor:
        return _Cursor(self.calls)


@pytest.fixture
def pg_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    @contextmanager
    def _connect() -> Iterator[_Conn]:
        yield _Conn(calls)

    monkeypatch.setattr(store_postgres, "connect", _connect)
    return calls


@pytest.mark.parametrize("tenant_id", [None, "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"])
def test_postgres_upsert_keeps_stored_content_and_approval_time(
    pg_calls: list[tuple[str, tuple[Any, ...]]], tenant_id: str | None
) -> None:
    store_postgres.PostgresDecisionStore().save(_decision(tenant_id=tenant_id))
    sql, params = pg_calls[0]
    conflict = sql.split("ON CONFLICT (id) DO UPDATE SET", 1)[1]
    assert "resolved_at = COALESCE(EXCLUDED.resolved_at, decisions.resolved_at)" in conflict
    assert "sprint_number = COALESCE(decisions.sprint_number" in conflict
    assert "structured_plan = COALESCE(decisions.structured_plan" in conflict
    assert "jsonb_each(decisions.payload)" in conflict
    # Every placeholder has a value, and the frozen key list binds last.
    assert sql.count("%s") == len(params)
    assert params[-1] == list(IMMUTABLE_PROPOSAL_FIELDS)


# ---- planning prompt ----------------------------------------------------------


def test_sprint_context_names_the_sprint_and_today() -> None:
    block = _sprint_context_block(2, today=date(2026, 12, 5))
    assert "Sprint 2" in block
    assert "2026-12-05" in block


def test_sprint_context_without_a_number_still_dates_the_plan() -> None:
    block = _sprint_context_block(None, today=date(2026, 12, 5))
    assert "2026-12-05" in block
    assert "Sprint None" not in block


def test_planning_passes_the_sprint_number_to_every_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    seen: dict[str, Any] = {}

    def failed_debate(**kwargs: Any) -> str:
        seen["debate"] = kwargs["sprint_number"]
        raise RuntimeError("debate failed")

    def fallback(**kwargs: Any) -> str:
        seen["legacy"] = kwargs["sprint_number"]
        return '{"goal":"g"}'

    def retry(**kwargs: Any) -> str:
        seen["retry"] = kwargs["sprint_number"]
        return '{"goal":"g","docs":[{"title":"Guide"}]}'

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", failed_debate)
    monkeypatch.setattr(planning, "_run_legacy_planning_pipeline", fallback)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", retry)

    decision = run_planning_crew(manifest, dry_run=False, api_key="test", sprint_number=2)

    assert seen == {"debate": 2, "legacy": 2, "retry": 2}
    assert decision.summary == f"Sprint 2 proposal for {manifest.name}"
