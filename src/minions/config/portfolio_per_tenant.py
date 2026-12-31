"""Load every tenant's project manifests from Postgres.

Mirrors ``models.manifest.load_active_manifests`` but reads ``tenant_projects``
(written by the web onboarding wizard) instead of projects/*.yaml on disk.
Each returned Manifest carries its owning ``tenant_id`` so downstream code
(GitHub auth, notify, activity logging) can branch on it.
"""

from __future__ import annotations

import json
import logging
import os

from minions.db.connection import connect
from minions.models.manifest import Manifest
from minions.settings.model import TeamSettings

logger = logging.getLogger(__name__)


def load_tenant_manifests() -> dict[str, Manifest]:
    """Every tenant's manifests, keyed ``f"{tenant_id}:{project}"`` to avoid
    collisions between tenants (or with the founder's own project names).

    Skips (and logs) any row that fails Manifest validation instead of
    aborting the whole sweep — one bad tenant manifest shouldn't take down
    every other project's cron run.
    """
    manifests: dict[str, Manifest] = {}
    errors: dict[str, str] = {}
    with connect() as conn, conn.cursor() as cur:
        # team-presets D4: the owner's chosen team rides along from settings.
        cur.execute(
            "SELECT tp.tenant_id, tp.project, tp.manifest_json, ps.settings->'team' "
            "FROM tenant_projects tp LEFT JOIN project_settings ps "
            "ON ps.tenant_id::text = tp.tenant_id::text "
            "AND ps.project = COALESCE(tp.manifest_json->>'name', tp.project)"
        )
        rows = cur.fetchall()

    for row in rows:
        tenant_id, project, manifest_json = row[0], row[1], row[2]
        team = row[3] if len(row) > 3 else None
        try:
            raw = manifest_json if isinstance(manifest_json, dict) else json.loads(manifest_json)
            raw = {**raw, "tenant_id": str(tenant_id)}
            # Older tenant_projects rows may predate the required owner field.
            raw.setdefault("owner", "unknown")
            m = Manifest.model_validate(raw)
            m.crew_team = parse_team(team, f"{tenant_id}:{project}")
            manifests[f"{tenant_id}:{project}"] = m
        except Exception as e:  # noqa: BLE001 — one bad tenant manifest shouldn't block others
            logger.warning(
                "tenant_projects row %s/%s failed to parse/validate: %s", tenant_id, project, e
            )
            errors[f"{tenant_id}:{project}"] = _first_line(e)

    _LOAD_ERRORS.clear()
    _LOAD_ERRORS.update(errors)
    return manifests


def parse_team(raw: object, where: str) -> TeamSettings | None:
    """A stored team, or None when there is none or it does not validate
    (the crew then keeps its manifest team, and the reason is logged)."""
    if raw is None:
        return None
    try:
        doc = raw if isinstance(raw, dict) else json.loads(str(raw))
        return None if doc is None else TeamSettings.model_validate(doc)
    except Exception as e:  # noqa: BLE001 — a bad team never blocks a crew
        logger.warning("project_settings team for %s is not readable: %s", where, e)
        return None


def load_founder_teams(projects: list[str]) -> dict[str, TeamSettings]:
    """The founder's saved teams for these YAML projects, by project name."""
    founder = (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
    if not founder or not projects:
        return {}
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT project, settings->'team' FROM project_settings "
            "WHERE tenant_id::text = %s AND project = ANY(%s)",
            (founder, projects),
        )
        rows = cur.fetchall()
    out: dict[str, TeamSettings] = {}
    for project, team in rows:
        parsed = parse_team(team, f"founder:{project}")
        if parsed is not None:
            out[project] = parsed
    return out


# Why each skipped row failed, from the last load in this process (#269):
# a job that can't find its manifest names the parse problem instead of
# "not found", which sent the last investigation looking in the wrong place.
_LOAD_ERRORS: dict[str, str] = {}


def manifest_load_error(tenant_id: str | None, project: str) -> str | None:
    """The reason the tenant's manifest for ``project`` failed to load, if it did."""
    if not tenant_id:
        return None
    return _LOAD_ERRORS.get(f"{tenant_id}:{project}")


def _first_line(e: Exception) -> str:
    # A pydantic ValidationError is multi-line; keep the field and the message.
    lines = [ln.strip() for ln in str(e).splitlines() if ln.strip()]
    return "; ".join(lines[1:3]) if len(lines) > 1 else (lines[0] if lines else repr(e))
