"""Founder-projects backfill + parity tests (PR 5 task 7, F1/D7)."""

from __future__ import annotations

from minions.founder_projects import (
    InMemoryFounderProjectStore,
    backfill_founder_projects,
    founder_parity_check,
    prefer_founder_db_rows,
)
from minions.models.manifest import Manifest

FOUNDER = "22042ccc-806e-4a95-97d8-cc3339d23023"

_YAML = """\
name: {name}
description: founder project {name}
source:
  kind: github
  path: /tmp/{slug}
  repo: sagacioussid02/{repo}
  default_branch: main
weekly_budget_usd: {weekly}
monthly_budget_usd: {monthly}
owner: siddharthuncc@gmail.com
"""


def _portfolio() -> dict[str, str]:
    return {
        "aaag": _YAML.format(name="AaaG", slug="aaag", repo="aaag", weekly=1.0, monthly=4.0),
        "quantumanic": _YAML.format(
            name="quantumanic", slug="quantumanic", repo="qxplore", weekly=1.0, monthly=4.0
        ),
        "sidspace": _YAML.format(
            name="sidspace", slug="sidspace", repo="sidspace", weekly=0.5, monthly=2.0
        ),
        "sonicrochet": _YAML.format(
            name="sonicrochet", slug="sonicrochet", repo="sonicrochet", weekly=1.0, monthly=4.0
        ),
        "twin": _YAML.format(name="twin", slug="twin", repo="personas", weekly=1.0, monthly=4.0),
    }


def test_backfill_creates_all_five_and_is_idempotent() -> None:
    store = InMemoryFounderProjectStore()
    report = backfill_founder_projects(store, tenant_id=FOUNDER, yaml_by_slug=_portfolio())
    assert sorted(report.created) == ["aaag", "quantumanic", "sidspace", "sonicrochet", "twin"]
    assert report.errors == {}
    assert store.list_slugs(FOUNDER) == ["aaag", "quantumanic", "sidspace", "sonicrochet", "twin"]
    # The verified production mapping: quantumanic -> qxplore, twin -> personas.
    assert (
        store.get_manifest_json(FOUNDER, "quantumanic")["source"]["repo"]
        == "sagacioussid02/qxplore"
    )
    assert store.get_manifest_json(FOUNDER, "twin")["source"]["repo"] == "sagacioussid02/personas"

    again = backfill_founder_projects(store, tenant_id=FOUNDER, yaml_by_slug=_portfolio())
    assert again.created == [] and again.updated == []
    assert sorted(again.unchanged) == ["aaag", "quantumanic", "sidspace", "sonicrochet", "twin"]


def test_backfill_preserves_planning_guidance() -> None:
    store = InMemoryFounderProjectStore()
    store.upsert_manifest_json(FOUNDER, "aaag", {"name": "AaaG", "planning_guidance": "keep me"})
    backfill_founder_projects(store, tenant_id=FOUNDER, yaml_by_slug=_portfolio())
    assert store.get_manifest_json(FOUNDER, "aaag")["planning_guidance"] == "keep me"


def test_parity_check_reports_missing_and_mismatched() -> None:
    store = InMemoryFounderProjectStore()
    divergences = founder_parity_check(store, tenant_id=FOUNDER, yaml_by_slug=_portfolio())
    assert {d.slug for d in divergences if d.field == "row"} == {
        "aaag",
        "quantumanic",
        "sidspace",
        "sonicrochet",
        "twin",
    }
    backfill_founder_projects(store, tenant_id=FOUNDER, yaml_by_slug=_portfolio())
    assert founder_parity_check(store, tenant_id=FOUNDER, yaml_by_slug=_portfolio()) == []

    tampered = _portfolio()
    tampered["sidspace"] = _YAML.format(
        name="sidspace", slug="sidspace", repo="sidspace", weekly=9.0, monthly=2.0
    )
    divergences = founder_parity_check(store, tenant_id=FOUNDER, yaml_by_slug=tampered)
    assert [(d.slug, d.field) for d in divergences] == [("sidspace", "weekly_budget_usd")]


def test_db_rows_win_over_yaml_only_after_backfill() -> None:
    yaml_manifest = Manifest.model_validate(
        {
            "name": "AaaG",
            "description": "yaml copy",
            "source": {"kind": "github", "path": "/tmp", "repo": "sagacioussid02/aaag"},
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 4.0,
            "owner": "o@o",
        }
    )
    db_manifest = yaml_manifest.model_copy(update={"tenant_id": FOUNDER})
    manifests = {"AaaG": yaml_manifest, f"{FOUNDER}:aaag": db_manifest}
    out = prefer_founder_db_rows(manifests, founder_tenant_id=FOUNDER)
    assert list(out) == [f"{FOUNDER}:aaag"]
    # No DB rows yet: YAML stands (fallback not removed by this helper).
    out = prefer_founder_db_rows({"AaaG": yaml_manifest}, founder_tenant_id=FOUNDER)
    assert list(out) == ["AaaG"]
