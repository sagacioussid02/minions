"""The settings backfill (project-settings task 6, design D6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from minions.models.manifest import load_active_manifests
from minions.settings.backfill import CATEGORIES, run_backfill
from minions.settings.model import ProjectSettings
from minions.settings.store import SettingsStore

REPO = Path(__file__).resolve().parents[1]
FOUNDER = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def _m(name: str, **over: Any) -> Any:
    base = next(iter(load_active_manifests(REPO / "projects").values()))
    return base.model_copy(update={"name": name, **over})


def _portfolio() -> list[Any]:
    return [
        _m("founder-a", tenant_id=None),
        _m("tenant-on", tenant_id="t1", autonomy_consented_at=NOW - timedelta(days=1),
           autonomy_expires_at=NOW + timedelta(days=29)),
        _m("tenant-off", tenant_id="t1"),
        _m("tenant-expired", tenant_id="t2", autonomy_consented_at=NOW - timedelta(days=40),
           autonomy_expires_at=NOW - timedelta(days=10)),
    ]  # fmt: skip


def test_a_dry_run_counts_and_writes_nothing(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    report = run_backfill(_portfolio(), store, founder_tenant_id=FOUNDER, dry_run=True, now=NOW)
    assert report.would_write == 4
    assert report.counts[CATEGORIES[0]] == 1
    assert report.counts[CATEGORIES[1]] == 1
    assert report.counts[CATEGORIES[2]] == 2
    assert store.get(FOUNDER, "founder-a") is None


def test_a_live_run_writes_version_1_by_migration_and_is_idempotent(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    run_backfill(_portfolio(), store, founder_tenant_id=FOUNDER, dry_run=False, now=NOW)
    founder = store.get(FOUNDER, "founder-a")
    assert founder is not None and founder.version == 1 and founder.updated_by == "migration"
    assert founder.settings.permissions.merge == "crew_low_medium"
    on, off = store.get("t1", "tenant-on"), store.get("t1", "tenant-off")
    assert on is not None and on.settings.permissions.merge == "crew_low_medium"
    assert on.settings.permissions.consent is not None
    assert on.settings.permissions.consent.consented_at == NOW - timedelta(days=1)
    assert off is not None and off.settings.permissions.merge == "owner_only"
    expired = store.get("t2", "tenant-expired")
    assert expired is not None and expired.settings.permissions.consent is not None  # copied

    again = run_backfill(_portfolio(), store, founder_tenant_id=FOUNDER, dry_run=False, now=NOW)
    assert again.would_write == 0 and again.counts[CATEGORIES[3]] == 4
    assert store.get(FOUNDER, "founder-a").version == 1  # type: ignore[union-attr]


def test_a_saved_row_is_never_overwritten(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    store.save("t1", "tenant-on", ProjectSettings(), by="owner", expected_version=0)
    run_backfill(_portfolio(), store, founder_tenant_id=FOUNDER, dry_run=False, now=NOW)
    kept = store.get("t1", "tenant-on")
    assert (
        kept is not None
        and kept.updated_by == "owner"
        and kept.settings.permissions.merge == "owner_only"
    )


def test_founder_projects_are_skipped_without_a_founder_tenant(tmp_path: Path) -> None:
    report = run_backfill(_portfolio(), SettingsStore(tmp_path / "s.json"), founder_tenant_id=None)
    assert report.counts[CATEGORIES[4]] == 1 and report.would_write == 3


def test_the_report_has_counts_and_no_project_names(tmp_path: Path) -> None:
    report = run_backfill(
        _portfolio(), SettingsStore(tmp_path / "s.json"), founder_tenant_id=FOUNDER, now=NOW
    )
    text = "\n".join(report.lines())
    assert "would write 4" in text and "high-risk PRs now come to the owner" in text
    for p in _portfolio():
        assert p.name not in text


def test_the_cli_is_a_dry_run_by_default(tmp_path: Path, monkeypatch: Any) -> None:
    from minions import __main__ as cli

    store = SettingsStore(tmp_path / "s.json")
    monkeypatch.setattr(cli, "make_settings_store", lambda *_a, **_k: store)
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    result = CliRunner().invoke(cli.app, ["settings", "backfill"])
    assert result.exit_code == 0, result.output
    assert "dry run" in result.output
    assert not (tmp_path / "s.json").exists()
