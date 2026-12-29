"""The production entry point for one project's refresh (company-knowledge K-2).

Resolves the project's canonical identity (project id, generation and repo)
from its ``tenant_projects`` row before any source access, refreshes it with
:func:`minions.intelligence.sources.live_source` inside the tenant's database
scope, and re-reads generation and repo inside the commit's transaction.
Every trigger (the CLI now; the catch-up tick and the planner in later tasks)
goes through here, so they share one write path. Nothing here raises.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from minions.intelligence.refresh import (
    DEFAULT_DEADLINE_SECONDS,
    Fence,
    RefreshResult,
    RefreshStore,
    refresh,
)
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
    due_at: datetime | None = None,
    deadline_at: datetime | None = None,
) -> RefreshResult:
    """``deadline_at`` (the catch-up visit's absolute end) bounds the refresh:
    its budget is what is left at the moment it starts, at most the default."""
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

        budget = float(DEFAULT_DEADLINE_SECONDS)
        if deadline_at is not None:
            budget = min(budget, (deadline_at - datetime.now(tz=UTC)).total_seconds())
            if budget <= 0:
                return RefreshResult("skipped", "deadline", "the visit had no time left")
        return refresh(
            canonical.ref,
            reason=reason,
            store=st,
            source_for=source,
            recheck=recheck_for(canonical, lambda: resolve(manifest)),
            dry_run=dry_run,
            due_at=due_at,
            deadline_seconds=budget,
        )


def enabled_tenant_projects(
    tenant_id: str,
    *,
    manifests: Mapping[str, Any] | None = None,
    resolve: Callable[[Any], tuple[Canonical | None, str]] = resolve_canonical,
    env: dict[str, str] | None = None,
    stop: Callable[[], bool] = lambda: False,
) -> tuple[list[Any], list[str]]:
    """The tenant's cohort projects, each with its canonical identity, and
    the cohort entries that name no project of this tenant."""
    from minions.intelligence.catchup import Project
    from minions.intelligence.cohort import enabled_projects

    wanted = set(enabled_projects(tenant_id, env))
    if not wanted:
        return [], []
    if manifests is None:
        from minions.config.portfolio_per_tenant import load_tenant_manifests

        manifests = load_tenant_manifests()
    found: list[Any] = []
    for m in manifests.values():
        if str(getattr(m, "tenant_id", "") or "") != tenant_id:
            continue
        if stop():
            break  # the visit's deadline covers discovery too
        canonical, _why = resolve(m)
        if canonical is not None and canonical.ref.project_id in wanted:
            found.append(Project(ref=canonical.ref, manifest=m, repo=canonical.repo))
            wanted.discard(canonical.ref.project_id)
    return sorted(found, key=lambda p: p.ref.project_id), sorted(wanted)


def catch_up_tenant(tenant_id: str, *, env: dict[str, str] | None = None) -> str:
    """One refresh-only catch-up visit for the tenant (K-2 task 2). One
    deadline covers discovery, reads, probes, deferrals and refreshes. The
    cohort and switch are re-read before every probe, deferral and refresh.
    Writes only for cohort projects, never calls a model, never raises."""
    from minions.db.connection import tenant_scope
    from minions.intelligence.catchup import VISIT_SECONDS, Probe, Project, run_visit
    from minions.intelligence.cohort import enabled
    from minions.intelligence.sources import live_source
    from minions.intelligence.store_factory import make_intelligence_store

    deadline = datetime.now(tz=UTC) + timedelta(seconds=VISIT_SECONDS)
    try:
        projects, missing = enabled_tenant_projects(
            tenant_id, env=env, stop=lambda: datetime.now(tz=UTC) >= deadline
        )
    except Exception as e:  # noqa: BLE001 - reported, never raised
        return f"knowledge refresh: the enabled projects could not be read ({type(e).__name__})"
    note = f"; {len(missing)} cohort entries name no project here" if missing else ""
    if not projects:
        return "knowledge refresh: no enabled project" + note

    def eligible(p: Project) -> bool:
        return enabled(p.ref.tenant_id, p.ref.project_id, env)[0]

    with tenant_scope(tenant_id):
        try:
            store: Any = make_intelligence_store()
        except Exception as e:  # noqa: BLE001 - an unavailable store is a result
            return f"knowledge refresh: the store is unavailable ({type(e).__name__})"

        def probe_for(p: Project, fence: Fence) -> Probe:
            src = live_source(
                p.manifest, p.ref, fence, repo=p.repo,
                manifest_now=lambda: manifest_now(p.ref.tenant_id, p.ref.name),
            )  # fmt: skip
            head, roster, direction = src.probe(fence)
            return Probe(head, roster, direction)

        def refresh_for(p: Project, due: Any, end: datetime) -> RefreshResult:
            return refresh_project(
                p.manifest, reason="catch_up", dry_run=False, store=store,
                due_at=due.due_at, deadline_at=end,
            )  # fmt: skip

        report = run_visit(
            projects, store=store, probe_for=probe_for, refresh_for=refresh_for,
            eligible=eligible, deadline=deadline,
        )  # fmt: skip
    return report.summary() + note


__all__ = [
    "Canonical",
    "catch_up_tenant",
    "enabled_tenant_projects",
    "manifest_now",
    "recheck_for",
    "refresh_project",
    "resolve_canonical",
    "resolve_ref",
]
