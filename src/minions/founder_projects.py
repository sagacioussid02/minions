"""Founder projects into tenant_projects (PR 5 task 7, decision F1/D7).

The founder is a tenant: its projects belong in ``tenant_projects``
under the founder tenant id, like everyone else's. Until now the
founder portfolio lived only as YAML in the minions-org repo's
``projects/`` directory, and HQ synthesized the founder's "projects"
from activity/cost history — which is how history ghosts (alpha /
beta / Demo) could pose as projects.

This module is the migration machinery:

* :data:`FOUNDER_PROJECTS` — the named mapping (slug, display name,
  source YAML) for the five founder projects, with the collision
  policy below.
* :func:`backfill_founder_projects` — idempotent upsert of the YAML
  portfolio into ``tenant_projects``. Re-running changes nothing;
  an existing row's ``planning_guidance`` is preserved (the web
  upsert's semantics).
* :func:`founder_parity_check` — the read-only parity check the spec
  requires BEFORE the YAML fallback is removed: YAML portfolio vs DB
  rows, field by field. The YAML fallback removal itself is a
  separately gated deployment step (see the PR 5 stage receipts);
  :func:`prefer_founder_db_rows` only makes DB rows win when they
  exist, which is a no-op until the backfill has run.

Collision policy: slugs are the YAML file stems (aaag, quantumanic,
sidspace, sonicrochet, twin) — the same keying tenant projects use.
Display names come from each manifest's own ``name``. A slug already
present under the FOUNDER tenant is the same project (upsert); the
same slug under another tenant is a different project and is never
touched. Demo/example projects in this repo's own ``projects/``
directory are NOT founder projects (design D8) and are excluded.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import yaml

from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FounderProjectMapping:
    slug: str
    display_name: str
    yaml_file: str  # path inside minions-org projects/


FOUNDER_PROJECTS: tuple[FounderProjectMapping, ...] = (
    FounderProjectMapping("aaag", "AaaG", "aaag.yaml"),
    FounderProjectMapping("quantumanic", "quantumanic", "quantumanic.yaml"),
    FounderProjectMapping("sidspace", "sidspace", "sidspace.yaml"),
    FounderProjectMapping("sonicrochet", "sonicrochet", "sonicrochet.yaml"),
    FounderProjectMapping("twin", "twin", "twin.yaml"),
)


class FounderProjectStore(Protocol):
    """tenant_projects access for the founder backfill/parity check."""

    def get_manifest_json(self, tenant_id: str, slug: str) -> dict[str, Any] | None: ...

    def upsert_manifest_json(
        self, tenant_id: str, slug: str, manifest_json: dict[str, Any]
    ) -> None:
        """Insert or replace the manifest, preserving any stored
        planning_guidance (the web upsert's semantics)."""
        ...

    def list_slugs(self, tenant_id: str) -> list[str]: ...


class InMemoryFounderProjectStore:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}

    def get_manifest_json(self, tenant_id: str, slug: str) -> dict[str, Any] | None:
        row = self.rows.get((tenant_id, slug))
        return dict(row) if row is not None else None

    def upsert_manifest_json(
        self, tenant_id: str, slug: str, manifest_json: dict[str, Any]
    ) -> None:
        existing = self.rows.get((tenant_id, slug)) or {}
        merged = dict(manifest_json)
        if existing.get("planning_guidance") and not merged.get("planning_guidance"):
            merged["planning_guidance"] = existing["planning_guidance"]
        self.rows[(tenant_id, slug)] = merged

    def list_slugs(self, tenant_id: str) -> list[str]:
        return sorted(slug for (tid, slug) in self.rows if tid == tenant_id)


class PostgresFounderProjectStore:
    def get_manifest_json(self, tenant_id: str, slug: str) -> dict[str, Any] | None:
        from minions.db.connection import connect

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT manifest_json FROM tenant_projects WHERE tenant_id = %s AND project = %s",
                (tenant_id, slug),
            )
            row = cur.fetchone()
        if row is None:
            return None
        raw = row[0]
        return raw if isinstance(raw, dict) else json.loads(raw)

    def upsert_manifest_json(
        self, tenant_id: str, slug: str, manifest_json: dict[str, Any]
    ) -> None:
        from minions.db.connection import connect

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenant_projects (tenant_id, project, manifest_json)
                VALUES (%s, %s, %s::jsonb)
                ON CONFLICT (tenant_id, project) DO UPDATE SET manifest_json =
                  CASE
                    WHEN tenant_projects.manifest_json->>'planning_guidance' IS NOT NULL
                     AND EXCLUDED.manifest_json->>'planning_guidance' IS NULL
                    THEN EXCLUDED.manifest_json
                         || jsonb_build_object('planning_guidance',
                              tenant_projects.manifest_json->>'planning_guidance')
                    ELSE EXCLUDED.manifest_json
                  END
                """,
                (tenant_id, slug, json.dumps(manifest_json)),
            )
            conn.commit()

    def list_slugs(self, tenant_id: str) -> list[str]:
        from minions.db.connection import connect

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT project FROM tenant_projects WHERE tenant_id = %s ORDER BY project",
                (tenant_id,),
            )
            return [str(r[0]) for r in cur.fetchall()]


def manifest_json_from_yaml(yaml_text: str) -> dict[str, Any]:
    """Validate a portfolio YAML document and return the manifest_json
    shape tenant_projects stores (no tenant_id — the loader injects it)."""
    raw = yaml.safe_load(yaml_text)
    manifest = Manifest.model_validate(raw)
    data = manifest.model_dump(mode="json", exclude_none=True)
    data.pop("tenant_id", None)
    return data


@dataclass
class FounderBackfillReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)


def backfill_founder_projects(
    store: FounderProjectStore,
    *,
    tenant_id: str,
    yaml_by_slug: dict[str, str],
) -> FounderBackfillReport:
    """Idempotently upsert the founder YAML portfolio into tenant_projects.

    ``yaml_by_slug`` maps slug → YAML text (the caller reads the files;
    in production they come from the minions-org working copy). A slug
    whose YAML fails validation is reported as an error and skipped —
    never written half-parsed.
    """
    report = FounderBackfillReport()
    for mapping in FOUNDER_PROJECTS:
        text = yaml_by_slug.get(mapping.slug)
        if text is None:
            report.errors[mapping.slug] = "no YAML supplied for this slug"
            continue
        try:
            manifest_json = manifest_json_from_yaml(text)
        except Exception as e:  # noqa: BLE001 — one bad YAML must not sink the backfill
            report.errors[mapping.slug] = str(e).splitlines()[0] if str(e) else repr(e)
            continue
        existing = store.get_manifest_json(tenant_id, mapping.slug)
        if existing is not None and _manifests_equal(existing, manifest_json):
            report.unchanged.append(mapping.slug)
            continue
        store.upsert_manifest_json(tenant_id, mapping.slug, manifest_json)
        (report.updated if existing is not None else report.created).append(mapping.slug)
    return report


def _manifests_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    keys = ("name", "weekly_budget_usd", "monthly_budget_usd")
    if any(a.get(k) != b.get(k) for k in keys):
        return False
    return (a.get("source") or {}).get("repo") == (b.get("source") or {}).get("repo")


@dataclass
class ParityDivergence:
    slug: str
    field: str
    yaml_value: Any
    db_value: Any


def founder_parity_check(
    store: FounderProjectStore,
    *,
    tenant_id: str,
    yaml_by_slug: dict[str, str],
) -> list[ParityDivergence]:
    """Read-only: YAML portfolio vs tenant_projects rows, field by field.

    An empty result is the gate for removing the YAML fallback (a
    separate deployment step). Any divergence — a missing row, a repo
    or budget that differs — blocks it.
    """
    out: list[ParityDivergence] = []
    for mapping in FOUNDER_PROJECTS:
        text = yaml_by_slug.get(mapping.slug)
        if text is None:
            out.append(ParityDivergence(mapping.slug, "yaml", "present", None))
            continue
        try:
            yaml_json = manifest_json_from_yaml(text)
        except Exception as e:  # noqa: BLE001
            out.append(ParityDivergence(mapping.slug, "yaml_valid", "valid", str(e)[:120]))
            continue
        db_json = store.get_manifest_json(tenant_id, mapping.slug)
        if db_json is None:
            out.append(ParityDivergence(mapping.slug, "row", "present", None))
            continue
        for key in ("name", "weekly_budget_usd", "monthly_budget_usd"):
            if yaml_json.get(key) != db_json.get(key):
                out.append(
                    ParityDivergence(mapping.slug, key, yaml_json.get(key), db_json.get(key))
                )
        yaml_repo = (yaml_json.get("source") or {}).get("repo")
        db_repo = (db_json.get("source") or {}).get("repo")
        if yaml_repo != db_repo:
            out.append(ParityDivergence(mapping.slug, "source.repo", yaml_repo, db_repo))
    return out


def prefer_founder_db_rows(
    manifests: dict[str, Manifest], *, founder_tenant_id: str | None
) -> dict[str, Manifest]:
    """When founder projects exist in tenant_projects, the DB rows win
    over the YAML-loaded copies of the same projects (the YAML entries
    are dropped, not merged). A no-op until the backfill has run — the
    YAML fallback stays until the gated removal step.
    """
    if not founder_tenant_id:
        return manifests
    db_names = {
        m.name
        for key, m in manifests.items()
        if key.startswith(f"{founder_tenant_id}:") and m.tenant_id == founder_tenant_id
    }
    if not db_names:
        return manifests
    return {
        key: m for key, m in manifests.items() if not (m.tenant_id is None and m.name in db_names)
    }


__all__ = [
    "FOUNDER_PROJECTS",
    "FounderBackfillReport",
    "FounderProjectMapping",
    "FounderProjectStore",
    "InMemoryFounderProjectStore",
    "ParityDivergence",
    "PostgresFounderProjectStore",
    "backfill_founder_projects",
    "founder_parity_check",
    "manifest_json_from_yaml",
    "prefer_founder_db_rows",
]
