"""Settings store against a real Postgres (migration 0047). Needs
``MINIONS_TEST_DATABASE_URL`` (a scratch database); skipped in CI."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.settings.model import Consent, Permissions, ProjectSettings
from minions.settings.store import StaleSettingsError

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")

MIGRATION = (
    Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0047_project_settings.sql"
)
T = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> object:
    import psycopg

    assert TEST_DB is not None
    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute(MIGRATION.read_text())  # idempotent
        conn.execute("TRUNCATE project_settings_changes, project_settings")
    from minions.settings.store_postgres import PostgresSettingsStore

    return PostgresSettingsStore()


def test_save_get_and_history_round_trip(store: object) -> None:
    s = store  # type: ignore[assignment]
    first = s.save(T, "demo", ProjectSettings(), by="migration", expected_version=0, now=NOW)  # type: ignore[attr-defined]
    crew = ProjectSettings(
        permissions=Permissions(merge="crew_low_medium", consent=Consent.granted(NOW))
    )
    second = s.save(T, "demo", crew, by="owner", expected_version=1, now=NOW + timedelta(minutes=1))  # type: ignore[attr-defined]
    assert (first.version, second.version) == (1, 2)
    got = s.get(T, "demo")  # type: ignore[attr-defined]
    assert got is not None and got.settings == crew and got.updated_by == "owner"
    lines = s.history(T, "demo")  # type: ignore[attr-defined]
    changed = {c.path for c in lines if c.version == 2}
    assert changed == {"permissions.merge", "permissions.consent"}
    merge = next(c for c in lines if c.version == 2 and c.path == "permissions.merge")
    assert (merge.before, merge.after) == ("owner_only", "crew_low_medium")
    assert s.get(OTHER, "demo") is None  # type: ignore[attr-defined]


def test_a_stale_edit_is_refused(store: object) -> None:
    s = store  # type: ignore[assignment]
    s.save(T, "demo", ProjectSettings(), by="u1", expected_version=0, now=NOW)  # type: ignore[attr-defined]
    s.save(T, "demo", ProjectSettings(), by="u1", expected_version=1, now=NOW)  # type: ignore[attr-defined]
    with pytest.raises(StaleSettingsError):
        s.save(T, "demo", ProjectSettings(), by="u2", expected_version=1, now=NOW)  # type: ignore[attr-defined]
    with pytest.raises(StaleSettingsError):
        s.save(T, "new", ProjectSettings(), by="u2", expected_version=2, now=NOW)  # type: ignore[attr-defined]
    got = s.get(T, "demo")  # type: ignore[attr-defined]
    assert got is not None and got.version == 2
