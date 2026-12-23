"""The MCP server's reads: counts, status, goals and changes, from a fake cursor."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from minions.mcp_server import queries as q
from minions.mcp_server import server as srv

T = datetime(2026, 12, 20, tzinfo=UTC)


class FakeCursor:
    """Answers by a fragment of the SQL; records the params it was given."""

    def __init__(self, answers: dict[str, list[tuple[Any, ...]]]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((sql, params))
        self._rows = next((v for k, v in self.answers.items() if k in sql), [])

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


def _cur() -> FakeCursor:
    return FakeCursor(
        {
            "FROM tenant_projects": [("sidspace", "sidspace"), ("aaag", "AaaG")],
            "FROM sprints": [
                (
                    3,
                    "running",
                    T,
                    T,
                    None,
                    {"goal": "Ship login", "items": [{"title": "Fix redirect"}]},
                )
            ],
            "FROM tasks": [("in_progress", 2), ("queued", 1)],
            "max(ts)": [(T,)],
            "FROM questions": [(1,)],
            "FROM initiative_pauses": [],
            "FROM project_baselines": [(T, "onboarding", "abc", {"has_ci": False})],
            "FROM project_summaries": [(T, T, [{"text": "Added login"}], [], "model")],
            "FROM engineer_runs": [(4,)],
        }
    )


def test_overview_counts_projects() -> None:
    out = srv.crew_overview_data(_cur(), "t-1")
    assert out["project_count"] == 2
    assert out["projects"][0]["sprint"] == "Sprint 3 (running)"
    assert out["projects"][0]["paused"] is False


def test_status_filters_by_name_case_blind() -> None:
    out = srv.project_status_data(_cur(), "t-1", "aaag")
    assert [p["project"] for p in out["projects"]] == ["AaaG"]
    p = out["projects"][0]
    assert p["tasks"] == {"in_progress": 2, "queued": 1}
    assert p["open_questions_for_you"] == 1


def test_sprint_goal_and_items() -> None:
    out = srv.sprint_goals_data(_cur(), "t-1", "sidspace")
    s = out["projects"][0]["sprint"]
    assert s["goal"] == "Ship login"
    assert s["items"] == ["Fix redirect"]


def test_changes_since_onboarding() -> None:
    out = srv.changes_since_onboarding_data(_cur(), "t-1", None)
    p = out["projects"][0]
    assert p["at_onboarding"]["source"] == "onboarding"
    assert p["merged_prs_since"] == 4
    assert p["what_changed"]["functional"] == [{"text": "Added login"}]


def test_unknown_project_matches_nothing() -> None:
    assert srv.project_status_data(_cur(), "t-1", "nope")["projects"] == []


def test_every_query_is_tenant_scoped() -> None:
    cur = _cur()
    srv.project_status_data(cur, "t-9", None)
    srv.changes_since_onboarding_data(cur, "t-9", None)
    assert cur.calls and all(params and params[0] == "t-9" for _, params in cur.calls)


def test_no_write_statements() -> None:
    cur = _cur()
    srv.crew_overview_data(cur, "t-1")
    srv.changes_since_onboarding_data(cur, "t-1", None)
    assert all(sql.lstrip().upper().startswith("SELECT") for sql, _ in cur.calls)


def test_a_missing_tenant_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_MCP_TENANT_ID", raising=False)
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    with pytest.raises(RuntimeError):
        srv.tenant_from_env()


def test_server_registers_four_tools() -> None:
    import asyncio

    tools = asyncio.run(srv.build_server("t-1").list_tools())
    assert {t.name for t in tools} == {
        "crew_overview",
        "project_status",
        "sprint_goals",
        "changes_since_onboarding",
    }


def test_resolve_helper() -> None:
    names = [("a", "Alpha")]
    assert q.resolve(names, None) == names
    assert q.resolve(names, "ALPHA") == names
