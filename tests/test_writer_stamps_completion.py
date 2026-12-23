"""Provenance completion tests (PR 5 task 10, S5).

Source-level pins, in the repo's style for SQL write paths: every
attributable write surface carries PR 1's writer stamps, migration
0055 adds the columns to exactly those tables, and a failed startup
emits its receipt on the PR 4 alert channel.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text()


def test_migration_0055_covers_the_remaining_tables() -> None:
    sql = _read("src/minions/db/migrations/0055_writer_stamps_completion.sql")
    for table in ("decisions", "tenant_projects", "tenants", "cost_log", "site_health_samples"):
        assert f"public.{table}" in sql
    for column in ("writer_fleet", "writer_commit", "writer_db"):
        assert sql.count(column) >= 5


def test_python_billing_and_site_health_writes_are_stamped() -> None:
    cost = _read("src/minions/cost.py")
    assert "writer_fleet, writer_commit, writer_db" in cost
    sentry = _read("src/minions/scheduled/site_sentry.py")
    assert "writer_fleet, writer_commit, writer_db" in sentry


def test_web_writes_are_stamped() -> None:
    for rel in (
        "web/lib/jobs.ts",
        "web/lib/tenant.ts",
        "web/lib/tenant-projects.ts",
        "web/lib/mutations.ts",
        "web/lib/onboarding.ts",
    ):
        text = _read(rel)
        assert "writerStamp()" in text, rel
        assert "writer_fleet" in text, rel
    stamp = _read("web/lib/writer-stamp.ts")
    assert '"web"' in stamp or "'web'" in stamp or 'writer_fleet: "web"' in stamp
    # The db label never carries a credential: it is built from host +
    # database name only.
    assert "password" not in stamp.lower()


def test_failed_startup_emits_its_receipt_out_of_band() -> None:
    main = _read("src/minions/__main__.py")
    assert '"startup_failed"' in main
    assert "emit_enforcement_alert" in main
