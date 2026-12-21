"""Tenant uniqueness disposition tests (PR 5 task 9)."""

from __future__ import annotations

from pathlib import Path

from minions.tenants import Tenant, duplicate_tenant_groups


def _tenant(tenant_id: str, clerk: str) -> Tenant:
    return Tenant(
        tenant_id=tenant_id,
        clerk_user_id=clerk,
        plan="free",
        founder=False,
        cost_cap_daily_usd=1.0,
        project_cap=1,
    )


def test_duplicate_groups_pick_the_earliest_tenant_id_as_winner() -> None:
    rows = [
        _tenant("b-tenant", "user_1"),
        _tenant("a-tenant", "user_1"),  # earliest wins, regardless of row order
        _tenant("c-tenant", "user_1"),
        _tenant("only", "user_2"),
    ]
    groups = duplicate_tenant_groups(rows)
    assert groups == {"user_1": {"winner": "a-tenant", "losers": ["b-tenant", "c-tenant"]}}


def test_no_duplicates_no_groups() -> None:
    assert duplicate_tenant_groups([_tenant("x", "u1"), _tenant("y", "u2")]) == {}


def test_gate_script_is_operator_run_not_a_migration() -> None:
    """The cleanup + constraint ship as a gated operator script: present,
    idempotent-shaped, and NOT in the auto-applied migrations directory."""
    root = Path(__file__).resolve().parents[1]
    script = root / "scripts" / "tenant_uniqueness_gate.sql"
    assert script.exists()
    text = script.read_text()
    assert "tenants_archive" in text
    assert "CREATE UNIQUE INDEX IF NOT EXISTS tenants_clerk_user_id_unique" in text
    assert not list((root / "src" / "minions" / "db" / "migrations").glob("*tenant*unique*"))
