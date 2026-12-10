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
export async function applyDeploymentUpdate(db: Sql, update: DeploymentUpdate): Promise<string[]> {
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
    RETURNING tp.project
  `) as Array<{ project: string }>;
  return rows.map((r) => r.project);
}
