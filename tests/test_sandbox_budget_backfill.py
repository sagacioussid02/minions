"""Issue #200: sandbox tenants onboarded before #183 keep a $2 weekly cap.

The backfill ships as a migration. These tests pin the properties that
keep it safe to run against production: it only rewrites the pre-#183
signature, never touches the separate lifetime cap, restores the same
defaults onboarding uses, and is a no-op where tenant_projects is absent.
"""

from __future__ import annotations

import re
from pathlib import Path

from minions.db.migrate import _migration_files

REPO_ROOT = Path(__file__).resolve().parents[1]
NAME = "0026_backfill_sandbox_tenant_budgets.sql"


def _sql() -> str:
    return dict(_migration_files())[NAME]


def _without_comments(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))


def test_backfill_is_packaged_and_runs_after_the_migrations_it_follows() -> None:
    names = [name for name, _ in _migration_files()]
    assert NAME in names
    assert all(n < NAME for n in names if n.startswith(("0012_", "0025_")))


def test_backfill_only_matches_the_pre_183_signature() -> None:
    sql = _without_comments(_sql())
    assert "created_at < TIMESTAMPTZ '2026-12-06 00:00:00+00'" in sql
    assert "(manifest_json->>'sandbox_budget_usd') IS NOT NULL" in sql
    for field in ("weekly_budget_usd", "monthly_budget_usd"):
        assert re.search(
            rf"\(manifest_json->>'{field}'\)::numeric\s*=\s*"
            r"\(manifest_json->>'sandbox_budget_usd'\)::numeric",
            sql,
        ), field


def test_backfill_restores_onboarding_defaults_and_keeps_the_lifetime_cap() -> None:
    sql = _without_comments(_sql())
    assert "jsonb_build_object('weekly_budget_usd', 25, 'monthly_budget_usd', 100)" in sql
    assert "sandbox_budget_usd'," not in sql  # never rewritten, only compared

    route = (REPO_ROOT / "web/app/api/onboard/projects/route.ts").read_text()
    assert "Number(p.weeklyBudgetUsd) || 25" in route
    assert "Number(p.monthlyBudgetUsd) || 100" in route


def test_backfill_is_a_no_op_without_tenant_projects() -> None:
    assert "to_regclass('public.tenant_projects') IS NULL" in _sql()
