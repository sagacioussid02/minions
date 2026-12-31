/**
 * Tenant Site Sentry: take a project's production URL from its own repo's
 * deployments (epic #262, openspec tenant-site-sentry D1 + D2).
 *
 * A successful production `deployment_status` from the GitHub App proves
 * the URL belongs to the tenant's repo, so it is the only way a tenant URL
 * gets monitored. Nobody types one in. GitHub Pages reports deployments in
 * the `github-pages` environment, whether the site deploys from a branch or
 * from an Actions workflow.
 *
 * This only records the URL. Probing happens in the Python worker, behind
 * the safe client (D4). The web never fetches a tenant URL.
 */

import { enqueueJob, siteSentryDeployKey } from "./jobs";

export type DeploymentStatusEvent = {
  action?: string;
  installation?: { id?: number };
  repository?: { full_name?: string };
  deployment?: {
    id?: number;
    sha?: string;
    environment?: string;
    production_environment?: boolean;
  };
  deployment_status?: {
    state?: string;
    environment?: string;
    environment_url?: string;
    created_at?: string;
  };
};

export type DeploymentUpdate = {
  installationId: number;
  repo: string;
  url: string;
  sha: string | null;
  deploymentId: number | null;
  seenAt: string;
};

// Environments treated as production when GitHub doesn't flag it itself.
const PRODUCTION_ENVIRONMENTS = new Set(["github-pages", "production"]);

function isProduction(event: DeploymentStatusEvent): boolean {
  if (event.deployment?.production_environment === true) return true;
  const env = (event.deployment_status?.environment ?? event.deployment?.environment ?? "")
    .trim()
    .toLowerCase();
  return PRODUCTION_ENVIRONMENTS.has(env);
}

/** A URL Sentry may record: https, a host, no credentials, port 443. */
export function acceptableUrl(raw: string | undefined): string | null {
  if (!raw) return null;
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return null;
  }
  if (u.protocol !== "https:" || !u.hostname || u.username || u.password) return null;
  if (u.port && u.port !== "443") return null;
  u.hash = "";
  return u.toString();
}

/** The URL update a `deployment_status` event carries, or null when none. */
export function deploymentUpdateFromEvent(event: DeploymentStatusEvent): DeploymentUpdate | null {
  if (event.deployment_status?.state !== "success") return null;
  const installationId = event.installation?.id;
  const repo = event.repository?.full_name;
  if (typeof installationId !== "number" || !repo) return null;
  if (!isProduction(event)) return null;
  const url = acceptableUrl(event.deployment_status.environment_url);
  if (!url) return null;
  return {
    installationId,
    repo,
    url,
    sha: event.deployment?.sha ?? null,
    deploymentId: event.deployment?.id ?? null,
    seenAt: event.deployment_status.created_at ?? new Date().toISOString(),
  };
}

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/**
 * Write the URL onto the tenant project that tracks ``repo``, limited to the
 * tenants that own the sending installation. Returns the projects updated.
 *
 * Only the `deploy` keys Sentry owns are touched, in one statement, so the
 * rest of the manifest can't be clobbered. A status older than the one that
 * set the current URL is ignored, so a late redelivery can't roll it back.
 */
export type UpdatedProject = { tenantId: string; project: string };

export async function applyDeploymentUpdate(
  db: Sql,
  update: DeploymentUpdate,
): Promise<UpdatedProject[]> {
  const rows = (await db`
    UPDATE tenant_projects tp
    SET manifest_json = tp.manifest_json || jsonb_build_object(
      'deploy',
      CASE WHEN jsonb_typeof(tp.manifest_json->'deploy') = 'object'
        THEN tp.manifest_json->'deploy' ELSE '{}'::jsonb END
      || jsonb_build_object(
        'production_url', ${update.url}::text,
        'production_url_source', 'deployment',
        -- ISO 8601 whatever the parameter is typed as (#269).
        'production_url_seen_at', to_jsonb(${update.seenAt}::timestamptz),
        'target', 'generic'
      )
    )
    WHERE lower(tp.manifest_json->'source'->>'repo') = lower(${update.repo})
      AND tp.tenant_id IN (
        SELECT gi.tenant_id
        FROM tenant_github_installations gi
        WHERE gi.installation_id = ${update.installationId}
      )
      AND (
        tp.manifest_json->'deploy'->>'production_url_seen_at' IS NULL
        OR (tp.manifest_json->'deploy'->>'production_url_seen_at')::timestamptz
          <= ${update.seenAt}::timestamptz
      )
    RETURNING tp.tenant_id::text AS tenant_id, tp.project
  `) as Array<{ tenant_id: string; project: string }>;
  return rows.map((r) => ({ tenantId: r.tenant_id, project: r.project }));
}

/** Seconds after a deploy before its first check: Pages' CDN needs a moment. */
export const DEPLOY_CHECK_DELAY_S = 60;

/**
 * Queue one deploy check per project the deploy updated (#262 D3/D5). Keyed
 * by commit, so a redelivered event queues nothing new. One attempt: a
 * failing site is the check's outcome, not a reason to run it again.
 */
export async function enqueueDeployChecks(
  db: Sql,
  update: DeploymentUpdate,
  projects: UpdatedProject[],
): Promise<number> {
  if (!update.sha) return 0;
  let created = 0;
  for (const p of projects) {
    const res = await enqueueJob(db, {
      tenantId: p.tenantId,
      kind: "site_sentry",
      project: p.project,
      dedupeKey: siteSentryDeployKey(p.tenantId, p.project, update.sha),
      payload: { sha: update.sha, deployment_id: update.deploymentId, environment_url: update.url },
      delaySeconds: DEPLOY_CHECK_DELAY_S,
      maxAttempts: 1,
    });
    if (res.created) created += 1;
  }
  return created;
}
