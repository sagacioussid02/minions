"""Operator-runner glue tests for scripts/run_founder_backfill.py.

The backfill/parity semantics themselves are covered by
tests/test_founder_projects.py; these cover the runner's own glue:
YAML loading from an org checkout, tenant resolution, report output,
and the exit-code contract (0 only when backfill is error-free AND
parity is clean). Runs against the in-memory store — no database.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from minions.founder_projects import InMemoryFounderProjectStore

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

_PROJECTS = {
    "aaag": ("AaaG", "aaag"),
    "quantumanic": ("quantumanic", "qxplore"),
    "sidspace": ("sidspace", "sidspace"),
    "sonicrochet": ("sonicrochet", "sonicrochet"),
    "twin": ("twin", "personas"),
}


def _runner() -> object:
    path = Path(__file__).resolve().parent.parent / "scripts" / "run_founder_backfill.py"
    spec = importlib.util.spec_from_file_location("run_founder_backfill", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve via sys.modules
    spec.loader.exec_module(module)
    return module


def _org_dir(tmp_path: Path, *, omit: str | None = None) -> Path:
    projects = tmp_path / "projects"
    projects.mkdir()
    for slug, (name, repo) in _PROJECTS.items():
        if slug == omit:
            continue
        (projects / f"{slug}.yaml").write_text(
            _YAML.format(name=name, slug=slug, repo=repo, weekly=1.0, monthly=4.0)
        )
    return tmp_path


def test_load_yaml_by_slug_reads_the_five_mappings(tmp_path: Path) -> None:
    runner = _runner()
    yaml_by_slug = runner.load_yaml_by_slug(_org_dir(tmp_path))
    assert sorted(yaml_by_slug) == ["aaag", "quantumanic", "sidspace", "sonicrochet", "twin"]


def test_run_clean_backfill_exits_zero_and_is_idempotent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = _runner()
    store = InMemoryFounderProjectStore()
    org = _org_dir(tmp_path)
    assert runner.run(org_dir=org, tenant_id=FOUNDER, store=store) == 0
    out = capsys.readouterr().out
    assert "created   (5)" in out
    assert "no divergences" in out
    # Re-run: everything unchanged, still clean.
    assert runner.run(org_dir=org, tenant_id=FOUNDER, store=store) == 0
    assert "unchanged (5)" in capsys.readouterr().out


def test_run_missing_yaml_exits_one_and_reports_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = _runner()
    store = InMemoryFounderProjectStore()
    code = runner.run(org_dir=_org_dir(tmp_path, omit="twin"), tenant_id=FOUNDER, store=store)
    assert code == 1
    out = capsys.readouterr().out
    assert "twin" in out  # backfill error + parity divergence both name it


def test_resolve_tenant_prefers_cli_then_env(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = _runner()
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", "from-env")
    assert runner._resolve_tenant("from-cli") == "from-cli"
    assert runner._resolve_tenant(None) == "from-env"
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID")
    assert runner._resolve_tenant(None) is None
