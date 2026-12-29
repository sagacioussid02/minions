"""The production entry point for one project's refresh (company-knowledge K-2).

Resolves the project's identity from ``tenant_projects`` and refreshes it with
:func:`minions.intelligence.sources.live_source`. Every trigger (the CLI now;
the catch-up tick and the planner in later tasks) goes through here, so they
share one write path. Nothing here raises: a missing identity, grant or
database is a reported outcome.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from minions.intelligence.refresh import RefreshResult, RefreshStore, refresh
from minions.startup.identity import ProjectRef, ProjectRefError


def resolve_ref(manifest: Any) -> tuple[ProjectRef | None, str]:
    """The project's uuid identity, or None and why (honest when unknown)."""
    tenant = getattr(manifest, "tenant_id", None)
    if not tenant:
        return None, "the project has no tenant (local or founder manifest)"
    from minions.db.connection import connect, has_database_url, tenant_scope
    from minions.startup.identity import resolve_project_ref

    if not has_database_url():
        return None, "no database, so the project's identity is unknown"
    try:
        with tenant_scope(str(tenant)), connect() as conn, conn.cursor() as cur:
            return resolve_project_ref(cur, str(tenant), name=manifest.name), ""
    except ProjectRefError as e:
        return None, f"no project identity: {e}"
    except Exception as e:  # noqa: BLE001 - unreadable identity is unknown
        return None, f"the project's identity could not be read ({type(e).__name__})"


def recheck_for(
    manifest: Any,
    ref: ProjectRef,
    resolve: Callable[[Any], tuple[ProjectRef | None, str]],
    source_repo: str | None,
) -> Any:
    """The commit's re-check: generation and repo unchanged. With a cursor
    (Postgres) the generation is read in the commit's own transaction; the
    JSON backend re-resolves the identity under its file lock."""

    def check(cur: Any) -> str | None:
        if cur is None:
            fresh, _ = resolve(manifest)
            if fresh is None or fresh.generation != ref.generation:
                return "generation_changed"
        else:
            cur.execute(
                "SELECT current_generation FROM tenant_projects "
                "WHERE tenant_id = %s AND project_id = %s",
                (ref.tenant_id, ref.project_id),
            )
            row = cur.fetchone()
            if row is None or int(row[0]) != ref.generation:
                return "generation_changed"
        expected = str(getattr(manifest.source, "repo", "") or "").lower()
        if not source_repo or source_repo.lower() != expected:
            return "repo_changed"
        return None

    return check


def refresh_project(
    manifest: Any,
    *,
    reason: str,
    dry_run: bool = True,
    store: RefreshStore | None = None,
    resolve: Callable[[Any], tuple[ProjectRef | None, str]] = resolve_ref,
    source_for: Callable[[ProjectRef], Any] | None = None,
) -> RefreshResult:
    ref, why = resolve(manifest)
    if ref is None:
        return RefreshResult("skipped", "no_identity", why)
    from minions.db.connection import tenant_scope
    from minions.intelligence.sources import live_source
    from minions.intelligence.store_factory import make_intelligence_store

    with tenant_scope(ref.tenant_id):
        st: Any = store or make_intelligence_store()
        if not hasattr(st, "commit_refresh"):
            return RefreshResult("failed", "storage", "this store has no refresh write path")

        opened: dict[str, Any] = {}

        def source(r: ProjectRef) -> Any:
            got = (source_for or (lambda rr: live_source(manifest, rr)))(r)
            opened["repo"] = getattr(got, "repo", None)
            return got

        def check(cur: Any) -> str | None:
            return recheck_for(manifest, ref, resolve, opened.get("repo"))(cur)  # type: ignore[no-any-return]

        return refresh(
            ref, reason=reason, store=st, source_for=source, recheck=check, dry_run=dry_run
        )


__all__ = ["recheck_for", "refresh_project", "resolve_ref"]
