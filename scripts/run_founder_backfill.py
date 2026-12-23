"""Operator runner for the founder-projects backfill (PR 5 task 7, F1/D7).

``src/minions/founder_projects.py`` ships the backfill + parity machinery
as a library; this script is how an operator runs it against a real
database. It reads the five founder YAML manifests from a minions-org
checkout, upserts them into ``tenant_projects`` under the founder tenant,
then runs the read-only parity check and prints every divergence.

Exit code is 0 only when the backfill reported no errors AND parity
found zero divergences — anything else exits 1, so the run can gate the
separately-gated YAML-fallback removal.

Usage::

    MINIONS_DATABASE_URL=... MINIONS_FOUNDER_TENANT_ID=<uuid> \\
        python scripts/run_founder_backfill.py --org-dir ~/minions-org
    python scripts/run_founder_backfill.py --org-dir ~/minions-org \\
        --tenant-id <uuid>

The database connection comes from the app's own chain
(``minions.db.connection.connect`` via the store); the operator supplies
``MINIONS_DATABASE_URL`` in the environment. This script never prints
the URL or any credential. The tenant has no fallback default: pass
``--tenant-id`` or set ``MINIONS_FOUNDER_TENANT_ID`` — writing real
founder rows under a guessed tenant is exactly what this must not do.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.founder_projects import (
    FOUNDER_PROJECTS,
    FounderBackfillReport,
    FounderProjectStore,
    ParityDivergence,
    PostgresFounderProjectStore,
    backfill_founder_projects,
    founder_parity_check,
)


def _resolve_tenant(cli_value: str | None) -> str | None:
    """--tenant-id → MINIONS_FOUNDER_TENANT_ID → None (caller errors)."""
    if cli_value:
        return cli_value
    return os.environ.get("MINIONS_FOUNDER_TENANT_ID") or None


def load_yaml_by_slug(org_dir: Path) -> dict[str, str]:
    """Read ``projects/<yaml_file>`` for each FOUNDER_PROJECTS mapping.

    A missing file leaves the slug out of the dict — the backfill and
    the parity check each report that slug (error / divergence) instead
    of the runner crashing before either can run.
    """
    out: dict[str, str] = {}
    for mapping in FOUNDER_PROJECTS:
        path = org_dir / "projects" / mapping.yaml_file
        if path.is_file():
            out[mapping.slug] = path.read_text()
    return out


def format_backfill_report(report: FounderBackfillReport) -> str:
    def _slugs(slugs: list[str]) -> str:
        return ", ".join(slugs) if slugs else "—"

    lines = [
        f"  created   ({len(report.created)}): {_slugs(report.created)}",
        f"  updated   ({len(report.updated)}): {_slugs(report.updated)}",
        f"  unchanged ({len(report.unchanged)}): {_slugs(report.unchanged)}",
        f"  errors    ({len(report.errors)}):",
    ]
    if report.errors:
        lines += [f"    - {slug}: {msg}" for slug, msg in sorted(report.errors.items())]
    else:
        lines[-1] = "  errors    (0): —"
    return "\n".join(lines)


def format_divergences(divergences: list[ParityDivergence]) -> str:
    if not divergences:
        return "  ✓ no divergences — tenant_projects matches the YAML portfolio."
    lines = [f"  ✗ {len(divergences)} divergence(s):"]
    lines += [
        f"    - {d.slug}.{d.field}: yaml={d.yaml_value!r} db={d.db_value!r}" for d in divergences
    ]
    return "\n".join(lines)


def run(*, org_dir: Path, tenant_id: str, store: FounderProjectStore) -> int:
    """Backfill then parity-check; 0 only if both are fully clean."""
    yaml_by_slug = load_yaml_by_slug(org_dir)
    report = backfill_founder_projects(store, tenant_id=tenant_id, yaml_by_slug=yaml_by_slug)
    print(f"Founder backfill (tenant {tenant_id!r}):")  # noqa: T201 — CLI output
    print(format_backfill_report(report))  # noqa: T201 — CLI output
    divergences = founder_parity_check(store, tenant_id=tenant_id, yaml_by_slug=yaml_by_slug)
    print("Parity check:")  # noqa: T201 — CLI output
    print(format_divergences(divergences))  # noqa: T201 — CLI output
    if report.errors or divergences:
        print("✗ Backfill/parity NOT clean — see above.")  # noqa: T201 — CLI output
        return 1
    print("✓ Backfill complete and parity clean.")  # noqa: T201 — CLI output
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--org-dir",
        required=True,
        type=Path,
        help="Path to a minions-org checkout (reads projects/<name>.yaml).",
    )
    parser.add_argument(
        "--tenant-id",
        default=None,
        help="Founder tenant id. Default: MINIONS_FOUNDER_TENANT_ID env var. "
        "One of the two is required — there is no fallback default.",
    )
    args = parser.parse_args()

    tenant_id = _resolve_tenant(args.tenant_id)
    if tenant_id is None:
        parser.error("--tenant-id not given and MINIONS_FOUNDER_TENANT_ID is not set")

    if not args.org_dir.is_dir():
        print(f"✗ --org-dir {args.org_dir} is not a directory.")  # noqa: T201 — CLI output
        return 2

    if not has_database_url():
        print("✗ No database URL resolved. Set MINIONS_DATABASE_URL and retry.")  # noqa: T201 — CLI output
        return 1

    return run(org_dir=args.org_dir, tenant_id=tenant_id, store=PostgresFounderProjectStore())


if __name__ == "__main__":
    raise SystemExit(main())
