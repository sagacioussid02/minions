"""One tenant project's Site Sentry tick (#262, openspec tenant-site-sentry D1-D4).

The worker runs this inside the tenant's ``tenant_scope``:

1. **Find the URL** if the project has none yet. Read the repo's latest
   successful production deployment through the GitHub App and record it
   exactly as the ``deployment_status`` webhook would. This catches a deploy
   that happened before the App could send the event (review of #263).
2. **Probe** the deployment-sourced URL through the safe client (D4), so no
   tenant URL is fetched by a plain client. Certificate expiry comes from
   the same handshake.
3. **Write samples** under the tenant's own id, never the founder's.

A down site is data, not an error: the function returns an outcome line and
the job succeeds. It raises only when the database or the manifest can't be
read, which is a job failure.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from minions.deployments.verifier import run_health_checks
from minions.models.deployment import DeploymentRecord
from minions.models.manifest import Manifest
from minions.scheduled.site_sentry import ProbeSample, SiteSentryOutcome, _persist_samples
from minions.sentry.safe_http import RefusedURLError, SafeResponse, check_url, safe_get

if TYPE_CHECKING:
    from minions.github.client import GitHubClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FoundDeployment:
    url: str
    seen_at: str
    sha: str | None


LoadManifest = Callable[[UUID, str], Manifest | None]
FindDeployment = Callable[[Manifest], FoundDeployment | None]
RecordUrl = Callable[[UUID, str, FoundDeployment], bool]
Fetch = Callable[[str, float], SafeResponse]
Persist = Callable[[str, list[SiteSentryOutcome], datetime], None]
# After each probe: update the alert (D5). Returns a note for the outcome line.
OnProbe = Callable[[UUID, str, str, SiteSentryOutcome, datetime], str | None]


class ManifestNotLoadedError(Exception):
    """The project's stored manifest exists but doesn't validate (#269)."""


class DeploymentsNotReadableError(Exception):
    """GitHub would not list the repo's deployments (no permission, or down)."""


def monitored_url(manifest: Manifest) -> str | None:
    """The URL Sentry may probe: only one that came from a deployment (D2)."""
    cfg = manifest.deploy
    if cfg.production_url_source != "deployment" or not cfg.production_url:
        return None
    try:
        check_url(cfg.production_url)
    except RefusedURLError:
        return None
    return cfg.production_url


def run_tenant_site_sentry(
    tenant_id: UUID,
    project: str,
    *,
    load_manifest: LoadManifest,
    find_deployment: FindDeployment,
    record_url: RecordUrl,
    fetch: Fetch | None = None,
    persist: Persist = _persist_samples,
    on_probe: OnProbe | None = None,
    now: datetime | None = None,
) -> str:
    """Run one tick for ``project`` (the ``tenant_projects`` slug). Returns
    the outcome line the job records."""
    manifest = load_manifest(tenant_id, project)
    if manifest is None:
        from minions.config.portfolio_per_tenant import manifest_load_error

        broken = manifest_load_error(str(tenant_id), project)
        if broken:
            # #269: a manifest that won't load is a failure, not a quiet skip.
            raise ManifestNotLoadedError(
                f"tenant manifest for project {project!r} failed to load: {broken}"
            )
        return f"skipped: no manifest for {project}"

    notes: list[str] = []
    url = monitored_url(manifest)
    if url is None:
        try:
            found = find_deployment(manifest)
        except DeploymentsNotReadableError as e:
            return f"no URL yet: {e}"
        if found is None:
            return "no URL yet: no successful production deployment found"
        try:
            check_url(found.url)
        except RefusedURLError as e:
            return f"no URL yet: deployment URL not usable ({e})"
        if record_url(tenant_id, project, found):
            notes.append(f"found {found.url} from a deployment")
        url = found.url
        manifest = manifest.model_copy(
            update={
                "deploy": manifest.deploy.model_copy(
                    update={"production_url": url, "production_url_source": "deployment"}
                )
            }
        )

    outcome = probe(manifest, url, fetch=fetch or _safe_fetch)
    at = now or datetime.now(tz=UTC)
    persist(str(tenant_id), [outcome], at)
    failing = [s for s in outcome.samples if not s.ok]
    if failing:
        first = failing[0]
        notes.append(
            f"{len(failing)} of {len(outcome.samples)} checks failing "
            f"({first.check_path}: {first.error or first.status_code})"
        )
    else:
        notes.append(f"{len(outcome.samples)} checks ok")
    if on_probe is not None and outcome.samples:
        alert = on_probe(tenant_id, project, url, outcome, at)
        if alert:
            notes.append(alert)
    return "; ".join(notes)


def probe(manifest: Manifest, url: str, *, fetch: Fetch) -> SiteSentryOutcome:
    """Probe ``url`` with the manifest's checks through ``fetch``. No image
    scraping, and certificate expiry from each probe's own handshake."""
    cfg = manifest.deploy.model_copy(update={"production_url": url, "check_image_assets": False})
    record = DeploymentRecord(
        project=manifest.name,
        merge_sha="synthetic",
        deploy_target="generic",
        production_url=url,
    )
    run_health_checks(config=cfg, record=record, fetch=fetch)
    paths = [c.path for c in cfg.health_checks] or ["/"]
    samples = [
        ProbeSample(
            check_path=paths[i] if i < len(paths) else r.url,
            ok=r.ok,
            status_code=r.actual_status,
            latency_ms=r.latency_ms,
            error=r.error,
            cert_expires_at=r.cert_not_after,
        )
        for i, r in enumerate(record.health_check_results)
        if r.kind == "path"
    ]
    return SiteSentryOutcome(project=manifest.name, status="probed", samples=samples)


def _safe_fetch(url: str, timeout: float) -> SafeResponse:
    return safe_get(url, timeout=timeout)


# ---- production wiring --------------------------------------------------------


def load_tenant_manifest(tenant_id: UUID, project: str) -> Manifest | None:
    from minions.config.portfolio_per_tenant import load_tenant_manifests

    return load_tenant_manifests().get(f"{tenant_id}:{project}")


def find_deployment_via_app(manifest: Manifest) -> FoundDeployment | None:
    """The repo's latest successful production deployment, via the App."""
    from minions.github.app_auth import get_installation_token
    from minions.github.client import GitHubClient, GitHubError

    repo = (manifest.source.repo or "").strip()
    if manifest.tenant_id is None or manifest.source.kind != "github" or "/" not in repo:
        return None
    try:
        token = get_installation_token(manifest.tenant_id)
    except Exception as e:  # noqa: BLE001 - reported in the outcome, not a crash
        raise DeploymentsNotReadableError(f"no GitHub App access ({e})") from e
    client: GitHubClient = GitHubClient(token=token, repo=repo)
    try:
        latest = client.latest_production_deployment()
    except GitHubError as e:
        if e.status_code in (403, 404):
            raise DeploymentsNotReadableError(
                "waiting for the GitHub App's Deployments permission"
            ) from e
        raise DeploymentsNotReadableError(f"could not read deployments ({e})") from e
    finally:
        client.close()
    if latest is None:
        return None
    url, seen_at, sha = latest
    return FoundDeployment(url=url, seen_at=seen_at or datetime.now(tz=UTC).isoformat(), sha=sha)


def record_deployment_url(tenant_id: UUID, project: str, found: FoundDeployment) -> bool:
    """Store the URL the way the webhook does (web/lib/deployment-webhook.ts).

    Only Sentry's ``deploy`` keys change, in one statement, and an older
    deployment can't replace a newer URL. Returns whether a row changed.
    """
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE tenant_projects tp
            SET manifest_json = tp.manifest_json || jsonb_build_object(
              'deploy',
              CASE WHEN jsonb_typeof(tp.manifest_json->'deploy') = 'object'
                THEN tp.manifest_json->'deploy' ELSE '{}'::jsonb END
              || jsonb_build_object(
                'production_url', %(url)s::text,
                'production_url_source', 'deployment',
                -- to_jsonb keeps ISO 8601; ::text gave "…+00", which the
                -- model rejected and which hid the whole manifest (#269).
                'production_url_seen_at', to_jsonb(%(seen_at)s::timestamptz),
                'target', 'generic'
              )
            )
            WHERE tp.tenant_id = %(tenant_id)s AND tp.project = %(project)s
              AND (
                tp.manifest_json->'deploy'->>'production_url_seen_at' IS NULL
                OR (tp.manifest_json->'deploy'->>'production_url_seen_at')::timestamptz
                  <= %(seen_at)s::timestamptz
              )
            """,
            {
                "url": found.url,
                "seen_at": found.seen_at,
                "tenant_id": str(tenant_id),
                "project": project,
            },
        )
        return bool(cur.rowcount)
