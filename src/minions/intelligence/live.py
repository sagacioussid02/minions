"""Gather live inputs and refresh one project (company-knowledge K-2).

The one production entry point for every trigger: the CLI, the
``intelligence_refresh`` job and the inline refresh before planning. Each
source that cannot be reached is a recorded gap; nothing here raises for a
missing token, repo or direction. A project with no tenant uuid (local JSON
mode) is skipped with a reason and plans exactly as before.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from minions.intelligence.collect import GitSnapshot
from minions.intelligence.refresh import (
    RefreshResult,
    gather_github,
    gather_owner,
    refresh,
    refresh_enabled,
)
from minions.intelligence.store import IntelligenceStoreLike
from minions.models.manifest import Manifest
from minions.startup.identity import ProjectRef, ProjectRefError

DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "data" / "repos"


def resolve_ref(manifest: Manifest) -> tuple[ProjectRef | None, str]:
    """The project's uuid identity from ``tenant_projects``, or None and why."""
    from minions.baseline.capture import baseline_tenant
    from minions.db.connection import connect, has_database_url, tenant_scope
    from minions.startup.identity import resolve_project_ref

    tenant = baseline_tenant(manifest)
    if tenant is None or not has_database_url():
        return None, "no project identity (no tenant or no database)"
    try:
        with tenant_scope(tenant), connect() as conn, conn.cursor() as cur:
            return resolve_project_ref(cur, tenant, name=manifest.name), ""
    except ProjectRefError as e:
        return None, f"no project identity: {e}"


def head_sha(root: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


def _roster(manifest: Manifest) -> dict[str, str] | None:
    try:
        from minions.agents.roster import project_role_slots

        return {r.value: r.value for r in project_role_slots(manifest)}
    except Exception:  # noqa: BLE001 - an unreadable team is a gap
        return None


def _direction(tenant_id: str, project: str) -> tuple[Any | None, bool]:
    try:
        from minions.direction.store import approved
        from minions.direction.store_factory import make_direction_store

        return approved(make_direction_store().history(tenant_id, project)), True
    except Exception:  # noqa: BLE001 - an unreadable direction is a gap
        return None, False


def _is_postgres(store: object) -> bool:
    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    return isinstance(store, PostgresIntelligenceStore)


def refresh_for_manifest(
    manifest: Manifest,
    *,
    reason: str,
    dry_run: bool = True,
    store: IntelligenceStoreLike | None = None,
    github_client: Any | None = None,
    cache_dir: Path = DEFAULT_CACHE,
    resolve: Callable[[Manifest], tuple[ProjectRef | None, str]] = resolve_ref,
    working_tree: Callable[[Manifest], Path] | None = None,
) -> RefreshResult:
    """Refresh one project's baseline from its default-branch checkout."""
    if not refresh_enabled():
        return RefreshResult("skipped", f"{reason}; refresh is switched off")
    ref, why = resolve(manifest)
    if ref is None:
        return RefreshResult("skipped", f"{reason}; {why}")

    from minions.db.connection import connect, has_database_url, tenant_scope
    from minions.intelligence.store_factory import make_intelligence_store

    with tenant_scope(ref.tenant_id):
        try:
            if working_tree is not None:
                root = working_tree(manifest)
            else:
                from minions.working_tree import resolve_working_tree

                root = resolve_working_tree(manifest, cache_dir=cache_dir)
            sha = head_sha(root)
        except Exception as e:  # noqa: BLE001 - no checkout: nothing to refresh from
            return RefreshResult("skipped", f"{reason}; checkout unavailable: {e}")
        st = store or make_intelligence_store()
        direction, direction_read = _direction(ref.tenant_id, manifest.name)
        return refresh(
            st,
            ref,
            snapshot=GitSnapshot(root, sha),
            github=gather_github(github_client, sha),
            owner=gather_owner(
                direction=direction, direction_read=direction_read, roster=_roster(manifest)
            ),
            reason=reason,
            dry_run=dry_run,
            transaction=connect if _is_postgres(st) and has_database_url() else None,
        )


def refresh_quietly(
    manifest: Manifest,
    *,
    reason: str,
    github_client: Any | None = None,
    run: Callable[..., RefreshResult] | None = None,
) -> str:
    """Refresh for a job that does something else first (progress summary
    after merges, planning). Never raises: the host job's outcome is its own,
    and a refresh that fails is one line in that job's summary."""
    try:
        result = (run or refresh_for_manifest)(
            manifest, reason=reason, dry_run=False, github_client=github_client
        )
    except Exception as e:  # noqa: BLE001 - never fail the host job
        return f"knowledge refresh failed: {type(e).__name__}: {str(e)[:200]}"
    return f"knowledge {result.summary()}"


__all__ = [
    "DEFAULT_CACHE",
    "head_sha",
    "refresh_for_manifest",
    "refresh_quietly",
    "resolve_ref",
]
