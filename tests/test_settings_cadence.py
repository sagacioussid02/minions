"""Planning cadence in HQ settings (delivery-floor task 8, design D9).

``ProjectSettings.planning_cadence_hours`` is the owner's sprint-window
length: an integer within 1–720, or None when unset. The window resolver's
effective cadence reads settings → manifest → 168.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from minions.models.manifest import Manifest
from minions.settings.derive import derived_settings, load_settings, settings_cadence_hours
from minions.settings.model import ProjectSettings
from minions.settings.store import SettingsStore
from minions.sprints.window import effective_cadence_hours

TID = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def _manifest(cadence: int | None = 168) -> Manifest:
    manifest = Manifest(
        name="demo",
        description="d",
        owner="o@example.com",
        source={"kind": "github", "repo": "acme/demo"},  # type: ignore[arg-type]
        weekly_budget_usd=10,
        monthly_budget_usd=40,
        tenant_id=TID,
    )
    if cadence is None:
        return manifest.model_copy(update={"planning_cadence_hours": None})
    return manifest.model_copy(update={"planning_cadence_hours": cadence})


# --- validation bounds -------------------------------------------------------


def test_cadence_defaults_to_unset() -> None:
    assert ProjectSettings().planning_cadence_hours is None


@pytest.mark.parametrize("hours", [1, 2, 24, 72, 168, 720])
def test_cadence_bounds_are_inclusive(hours: int) -> None:
    assert ProjectSettings(planning_cadence_hours=hours).planning_cadence_hours == hours


@pytest.mark.parametrize("hours", [0, -1, -24, 721, 9999])
def test_cadence_outside_1_to_720_is_rejected(hours: int) -> None:
    with pytest.raises(ValidationError):
        ProjectSettings(planning_cadence_hours=hours)


def test_cadence_must_be_a_whole_number_of_hours() -> None:
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"planning_cadence_hours": 72.5})
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"planning_cadence_hours": "weekly"})


# --- save/load round-trip ------------------------------------------------------


def test_cadence_survives_a_save_load_round_trip(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    settings = ProjectSettings(planning_cadence_hours=72)
    store.save(TID, "demo", settings, by="owner", expected_version=0, now=NOW)
    got = store.get(TID, "demo")
    assert got is not None and got.settings.planning_cadence_hours == 72
    changes = [
        c for c in store.history(TID, "demo", limit=50) if c.path == "planning_cadence_hours"
    ]
    assert [(c.before, c.after) for c in changes] == [(None, 72)]


def test_cadence_change_is_one_history_line(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    store.save(
        TID, "demo", ProjectSettings(planning_cadence_hours=72), by="o", expected_version=0, now=NOW
    )
    store.save(
        TID,
        "demo",
        ProjectSettings(planning_cadence_hours=120),
        by="o",
        expected_version=1,
        now=NOW,
    )
    lines = [c for c in store.history(TID, "demo", limit=50) if c.path == "planning_cadence_hours"]
    assert [(c.before, c.after) for c in lines] == [(72, 120), (None, 72)]


# --- derive exposes the setting -------------------------------------------------


def test_derived_settings_carry_the_manifest_cadence() -> None:
    derived = derived_settings(_manifest(120), NOW)
    assert settings_cadence_hours(derived) == 120
    assert settings_cadence_hours(None) is None
    assert settings_cadence_hours(ProjectSettings()) is None


@pytest.mark.parametrize("cadence", [1, 2])
def test_derived_settings_carry_a_sub_daily_manifest_cadence(cadence: int) -> None:
    # The manifest allows 1h and the settings bounds now start at 1h (D9),
    # so a sub-daily manifest cadence carries into the derived record.
    assert derived_settings(_manifest(cadence), NOW).planning_cadence_hours == cadence


def test_load_settings_exposes_a_saved_cadence(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    store.save(
        TID, "demo", ProjectSettings(planning_cadence_hours=48), by="o", expected_version=0, now=NOW
    )
    loaded = load_settings(store, TID, _manifest(120), NOW)
    assert loaded.source == "saved"
    assert settings_cadence_hours(loaded.settings) == 48


# --- the resolver: settings → manifest → 168 -------------------------------------


def test_resolver_prefers_the_settings_value() -> None:
    settings = ProjectSettings(planning_cadence_hours=72)
    assert effective_cadence_hours(_manifest(120), settings=settings) == 72
    assert effective_cadence_hours(None, settings=settings) == 72
    # The record wins over a raw override passed alongside it.
    assert effective_cadence_hours(_manifest(120), settings_override=96, settings=settings) == 72


def test_resolver_falls_back_to_the_manifest_then_168() -> None:
    unset = ProjectSettings()
    assert effective_cadence_hours(_manifest(120), settings=unset) == 120
    assert effective_cadence_hours(_manifest(None), settings=unset) == 168
    assert effective_cadence_hours(None, settings=unset) == 168
