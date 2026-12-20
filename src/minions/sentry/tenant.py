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
    from minions.activity import ActivityEntry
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
# After each probe: step the site-incident lifecycle (#532) — a sustained
# failure files crew work, a sustained recovery resolves it. Same shape.
OnIncident = OnProbe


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
    on_incident: OnIncident | None = None,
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
    if on_incident is not None and outcome.samples:
        incident = on_incident(tenant_id, project, url, outcome, at)
        if incident:
            notes.append(incident)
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


# ---- per-deploy check (D5, Chunk 4) ----------------------------------------------

CREW_BRANCH_PREFIX = "minions/eng/"
DEPLOY_PROBES = 3
DEPLOY_PROBE_GAP_S = 60.0


@dataclass(frozen=True)
class MergedPR:
    number: int
    node_id: str
    head: str
    html_url: str


FindMergedPR = Callable[[Manifest, str], MergedPR | None]
OpenRevert = Callable[[Manifest, MergedPR, str], str]
SendEmail = Callable[[str, str], None]
Record = Callable[["ActivityEntry"], None]
MarkOpen = Callable[[UUID, str, datetime, bool], None]


def run_deploy_check(
    tenant_id: UUID,
    project: str,
    sha: str,
    *,
    load_manifest: LoadManifest,
    find_merged_pr: FindMergedPR,
    open_revert: OpenRevert,
    send: SendEmail,
    record: Record,
    mark_open: MarkOpen,
    fetch: Fetch | None = None,
    persist: Persist = _persist_samples,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> str:
    """Check one deploy: up to 3 probes, 60 s apart, in this one run (D5).

    One pass is enough. If all 3 fail, the owner gets one email naming the
    commit. If that commit is the merge of a crew PR, a **draft** revert PR is
    opened and linked; nothing is ever merged. A human deploy gets the email
    only. A site failure is the outcome, not a job failure.
    """
    import time

    from minions.activity import ActivityEntry as Entry

    wait = sleep or time.sleep
    now = clock or (lambda: datetime.now(tz=UTC))
    short = sha[:7]
    manifest = load_manifest(tenant_id, project)
    if manifest is None:
        return f"skipped: no manifest for {project}"
    url = monitored_url(manifest)
    if url is None:
        return f"skipped: deploy {short} has no monitored URL"

    outcome: SiteSentryOutcome | None = None
    for attempt in range(1, DEPLOY_PROBES + 1):
        if attempt > 1:
            wait(DEPLOY_PROBE_GAP_S)
        outcome = probe(manifest, url, fetch=fetch or _safe_fetch)
        persist(str(tenant_id), [outcome], now())
        if outcome.samples and all(s.ok for s in outcome.samples):
            return f"deploy {short} ok (check {attempt} of {DEPLOY_PROBES})"
    failing = [s for s in outcome.samples if not s.ok] if outcome else []
    reason = (failing[0].error or f"HTTP {failing[0].status_code}") if failing else "no checks ran"
    notes = [f"deploy {short} failed all {DEPLOY_PROBES} checks ({reason})"]

    pr: MergedPR | None = None
    revert_url: str | None = None
    try:
        pr = find_merged_pr(manifest, sha)
    except Exception as e:  # noqa: BLE001 - the email still goes out
        notes.append(f"could not look up the PR: {e}")
    if pr is not None and pr.head.startswith(CREW_BRANCH_PREFIX):
        try:
            revert_url = open_revert(manifest, pr, url)
            notes.append(f"opened draft revert {revert_url}")
        except Exception as e:  # noqa: BLE001 - reported, never retried blindly
            notes.append(f"could not open a revert PR: {e}")

    at = now()
    subject, body = compose_deploy_email(project, url, sha, failing, pr, revert_url)
    emailed = True
    try:
        send(subject, body)
        notes.append("emailed the owner")
    except Exception as e:  # noqa: BLE001 - a notifier problem never fails the job
        emailed = False
        notes.append(f"owner email FAILED: {e}")
        record(
            Entry(
                timestamp=at,
                event="notification_failed",
                run_id=f"deploy-{project}-{short}",
                crew="site_sentry",
                project=project,
                decision_id="",
                agents=(),
                error=str(e)[:500],
                tenant_id=str(tenant_id),
                extra={"alert": "deploy", "url": url, "sha": sha},
            )
        )
    record(
        Entry(
            timestamp=at,
            event="deploy_check_failed",
            run_id=f"deploy-{project}-{short}",
            crew="site_sentry",
            project=project,
            decision_id="",
            agents=(),
            error=reason[:500],
            tenant_id=str(tenant_id),
            extra={
                "url": url,
                "sha": sha,
                "pr": pr.html_url if pr else None,
                "revert_pr": revert_url,
                "emailed": emailed,
            },
        )
    )
    mark_open(tenant_id, project, at, emailed)
    return "; ".join(notes)


def compose_deploy_email(
    project: str,
    url: str,
    sha: str,
    failing: list[ProbeSample],
    pr: MergedPR | None,
    revert_url: str | None,
) -> tuple[str, str]:
    lines = [f"  {s.check_path}: {s.error or f'HTTP {s.status_code}'}" for s in failing[:5]]
    source = f"PR #{pr.number} ({pr.html_url})" if pr else f"commit {sha[:7]}"
    if revert_url:
        action = (
            f"The crew opened a draft PR that reverts it: {revert_url}\n"
            "Review it and merge it if you want the old version back. Minions never merges it."
        )
    elif pr is not None and pr.head.startswith(CREW_BRANCH_PREFIX):
        action = "The crew tried to open a revert PR and couldn't; see HQ for why."
    else:
        action = "This deploy wasn't from a crew PR, so no revert was opened."
    body = (
        f"Your latest deploy of {project} ({source}, commit {sha[:12]}) went live, "
        f"and {url} failed all {DEPLOY_PROBES} checks over the next few minutes.\n\n"
        "What failed:\n" + ("\n".join(lines) or "  (no detail)") + f"\n\n{action}\n\n"
        "Minions keeps checking the site every 10 minutes and will email you once it's back.\n"
    )
    return f"Your latest deploy of {project} broke the site", body


# ---- per-deploy production wiring -------------------------------------------------


def find_merged_pr_via_app(manifest: Manifest, sha: str) -> MergedPR | None:
    from minions.github.app_auth import get_installation_token
    from minions.github.client import GitHubClient

    if manifest.tenant_id is None or not manifest.source.repo:
        return None
    client = GitHubClient(
        token=get_installation_token(manifest.tenant_id), repo=manifest.source.repo
    )
    try:
        found = client.merged_pull_request_for_commit(sha)
    finally:
        client.close()
    return MergedPR(**found) if found else None


def open_revert_via_app(manifest: Manifest, pr: MergedPR, url: str) -> str:
    from minions.github.app_auth import get_installation_token
    from minions.github.client import GitHubClient

    if manifest.tenant_id is None or not manifest.source.repo:
        raise ValueError("not a tenant GitHub project")
    client = GitHubClient(
        token=get_installation_token(manifest.tenant_id), repo=manifest.source.repo
    )
    try:
        return client.open_draft_revert(
            pull_request_node_id=pr.node_id,
            title=f"Revert #{pr.number}: it broke {url}",
            body=(
                f"Minions Site Sentry: after #{pr.number} deployed, {url} failed "
                f"{DEPLOY_PROBES} checks in a row. This draft reverts it.\n\n"
                "It is not merged automatically. Merge it if you want the previous "
                "version back, or close it and fix forward."
            ),
        )
    finally:
        client.close()
