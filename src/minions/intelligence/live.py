"""The production entry point for one project's refresh (company-knowledge K-2).

Resolves the project's canonical identity (project id, generation and repo)
from its ``tenant_projects`` row before any source access, refreshes it with
:func:`minions.intelligence.sources.live_source` inside the tenant's database
scope, and re-reads generation and repo inside the commit's transaction.
Every trigger (the CLI now; the catch-up tick and the planner in later tasks)
goes through here, so they share one write path. Nothing here raises.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from minions.intelligence.refresh import Fence, RefreshResult, RefreshStore, refresh
from minions.startup.identity import ProjectRef, ProjectRefError


@dataclass(frozen=True)
class Canonical:
    """A project's identity and repo as its row says now."""

    ref: ProjectRef
    repo: str


_ROW = (
    "SELECT project_id, current_generation, manifest_json->'source'->>'repo' "
    "FROM tenant_projects WHERE tenant_id = %s AND project_id = %s"
)


def _row_repo(raw: Any) -> str:
    return str(raw or "").strip().lower()


def resolve_canonical(manifest: Any) -> tuple[Canonical | None, str]:
    """The project's canonical identity and repo, or None and why. The
    manifest's own repo must equal the row's (no other project's manifest)."""
    tenant = getattr(manifest, "tenant_id", None)
    if not tenant:
        return None, "the project has no tenant (local or founder manifest)"
    from minions.db.connection import connect, has_database_url, tenant_scope
    from minions.startup.identity import resolve_project_ref

    if not has_database_url():
        return None, "no database, so the project's identity is unknown"
    try:
        with tenant_scope(str(tenant)), connect() as conn, conn.cursor() as cur:
            ref = resolve_project_ref(cur, str(tenant), name=manifest.name)
            cur.execute(_ROW, (ref.tenant_id, ref.project_id))
            row = cur.fetchone()
    except ProjectRefError as e:
        return None, f"no project identity: {e}"
    except Exception as e:  # noqa: BLE001 - unreadable identity is unknown
        return None, f"the project's identity could not be read ({type(e).__name__})"
    repo = _row_repo(row[2] if row else None)
    if not repo:
        return None, "the project's row names no repository"
    if _row_repo(getattr(manifest.source, "repo", None)) != repo:
        return None, "the manifest's repository is not the project's canonical repository"
    return Canonical(ref, repo), ""


def resolve_ref(manifest: Any) -> tuple[ProjectRef | None, str]:
    found, why = resolve_canonical(manifest)
    return (found.ref if found else None), why


def recheck_for(
    canonical: Canonical, resolve: Callable[[], tuple[Canonical | None, str]]
) -> Callable[[Any], str | None]:
    """The commit's re-check. On Postgres the row is read in the commit's own
    transaction (``FOR SHARE`` holds it until commit); the JSON backend
    re-resolves under its file lock. Generation and repo must be unchanged."""

    def check(cur: Any) -> str | None:
        if cur is not None:
            cur.execute(_ROW + " FOR SHARE", (canonical.ref.tenant_id, canonical.ref.project_id))
            row = cur.fetchone()
            if row is None:
                return "no_identity"
            generation, repo = int(row[1]), _row_repo(row[2])
        else:
            fresh, _ = resolve()
            if fresh is None:
                return "no_identity"
            generation, repo = fresh.ref.generation, fresh.repo
        if generation != canonical.ref.generation:
            return "generation_changed"
        if repo != canonical.repo:
            return "repo_changed"
        return None

    return check


def manifest_now(tenant_id: str, name: str) -> Any | None:
    """The project's manifest as its row says now (fresh configuration)."""
    from minions.config.portfolio_per_tenant import load_tenant_manifests

    return load_tenant_manifests().get(f"{tenant_id}:{name}")


def refresh_project(
    manifest: Any,
    *,
    reason: str,
    dry_run: bool = True,
    store: RefreshStore | None = None,
    resolve: Callable[[Any], tuple[Canonical | None, str]] = resolve_canonical,
    source_for: Callable[[ProjectRef, Fence], Any] | None = None,
) -> RefreshResult:
    found, why = resolve(manifest)
    if found is None:
        return RefreshResult("skipped", "no_identity", why)
    canonical = found
    from minions.db.connection import tenant_scope
    from minions.intelligence.sources import live_source
    from minions.intelligence.store_factory import make_intelligence_store

    with tenant_scope(canonical.ref.tenant_id):
        try:
            st: Any = store or make_intelligence_store()
        except Exception as e:  # noqa: BLE001 - an unavailable store is a result
            return RefreshResult(
                "failed", "storage", f"the store is unavailable ({type(e).__name__})"
            )
        if not hasattr(st, "commit_refresh"):
            return RefreshResult("failed", "storage", "this store has no refresh write path")

        def source(r: ProjectRef, fence: Fence) -> Any:
            if source_for is not None:
                return source_for(r, fence)
            return live_source(
                manifest, r, fence, repo=canonical.repo,
                manifest_now=lambda: manifest_now(r.tenant_id, r.name),
            )  # fmt: skip

        return refresh(
            canonical.ref,
            reason=reason,
            store=st,
            source_for=source,
            recheck=recheck_for(canonical, lambda: resolve(manifest)),
            dry_run=dry_run,
        )


__all__ = [
    "Canonical",
    "manifest_now",
    "recheck_for",
    "refresh_project",
    "resolve_canonical",
    "resolve_ref",
]
