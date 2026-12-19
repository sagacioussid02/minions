"""Issue #201: HQ must never display a run time no workflow will execute.

HQ reads its schedules from ``workflow_schedules.json`` and
``ritual_schedules.json``. These tests fail CI whenever an entry drifts
from the cron lines of the workflow it names, in either direction.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEDULED = REPO_ROOT / "src/minions/scheduled"
CRON_LINE = re.compile(r"^\s*-\s*cron:\s*['\"]([^'\"]+)['\"]", re.MULTILINE)


def _workflow_crons(workflow: str) -> list[str]:
    return CRON_LINE.findall((REPO_ROOT / workflow).read_text())


def _entries() -> list[tuple[str, dict]]:
    workflows = json.loads((SCHEDULED / "workflow_schedules.json").read_text())
    rituals = json.loads((SCHEDULED / "ritual_schedules.json").read_text())
    entries = [(k, v) for k, v in workflows.items() if not k.startswith("_")]
    entries += [(k, {**v, "crons": [v["cron"]]}) for k, v in rituals.items()]
    return entries


@pytest.mark.parametrize(
    ("name", "entry"), _entries(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_displayed_schedule_matches_its_workflow(name: str, entry: dict) -> None:
    assert sorted(_workflow_crons(entry["workflow"])) == sorted(entry["crons"]), name


@pytest.mark.parametrize(
    ("name", "entry"), _entries(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_every_schedule_says_who_it_runs_for(name: str, entry: dict) -> None:
    assert entry["audience"] in {"founder", "tenants"}, name


def test_the_tenant_runner_runs_even_where_founder_crons_are_disabled() -> None:
    """This repo sets MINIONS_DISABLE_CRON, which skips every scheduled run
    that goes through _cron-shared.yml. dispatcher.yml is the only runner
    tenants have (the org repo's sweeps are founder-only), so it must opt out
    of that guard or the queue would never drain."""
    workflow = (REPO_ROOT / ".github/workflows/dispatcher.yml").read_text()
    assert "run_when_cron_disabled: true" in workflow
    assert "worker --once" in workflow
    assert "concurrency:" not in workflow, "parallel workers are intended (design.md)"
    shared = (REPO_ROOT / ".github/workflows/_cron-shared.yml").read_text()
    assert "inputs.run_when_cron_disabled" in shared


def test_the_hourly_tenant_execute_schedule_is_retired() -> None:
    """Cutover (#212): the worker and the #205 backstop must not both execute."""
    workflow = (REPO_ROOT / ".github/workflows/tenant_execute_approved.yml").read_text()
    assert "schedule:" not in workflow
    assert "workflow_dispatch:" in workflow
