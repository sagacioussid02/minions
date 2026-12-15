/**
 * tenant_projects read/write (P7). The per-tenant equivalent of
 * projects/*.yaml; manifest_json is shaped like the Python `Manifest` model
 * so the cron's load_tenant_manifests() can Manifest.model_validate it at
 * go-live.
 */

import { sql } from "./db";

export async function countProjects(tenantId: string): Promise<number> {
  const db = sql();
  const rows = (await db`
    SELECT count(*)::int AS n FROM tenant_projects WHERE tenant_id = ${tenantId}
  `) as { n: number }[];
  return rows[0]?.n ?? 0;
}

export type TenantProjectSummary = { project: string; name: string; description: string };

/** Project slugs + display names for the dossier step (Step C). */
export async function listProjects(tenantId: string): Promise<TenantProjectSummary[]> {
  const db = sql();
  // manifest_json->>'name'/'description' can be NULL if those keys are ever
  // missing (defensive — buildManifest() always sets them today); normalize
  // here so callers get real strings instead of a type that lies about it.
  const rows = (await db`
    SELECT project, manifest_json->>'name' AS name, manifest_json->>'description' AS description
    FROM tenant_projects WHERE tenant_id = ${tenantId} ORDER BY created_at
  `) as { project: string; name: string | null; description: string | null }[];
  return rows.map((r) => ({
    project: r.project,
    name: r.name ?? r.project,
    description: r.description ?? "",
  }));
}

export async function createProject(
  tenantId: string,
  project: string,
  manifest: Record<string, unknown>,
): Promise<void> {
  const db = sql();
  await db`
    INSERT INTO tenant_projects (tenant_id, project, manifest_json)
    VALUES (${tenantId}, ${project}, ${JSON.stringify(manifest)}::jsonb)
    ON CONFLICT (tenant_id, project) DO UPDATE SET manifest_json =
      CASE WHEN tenant_projects.manifest_json ? 'planning_guidance'
        THEN jsonb_set(
          EXCLUDED.manifest_json,
          '{planning_guidance}',
          tenant_projects.manifest_json->'planning_guidance'
        )
        ELSE EXCLUDED.manifest_json
      END
  `;
}

/** A repo the user picked in Step A, carried in onboarding payload. */
export type PickedRepo = { full_name: string; default_branch: string };

/** Build a Manifest-shaped dict from the Step B form for one project. */
export function buildManifest(input: {
  name: string;
  description: string;
  repoFullName: string;
  defaultBranch: string;
  weeklyBudgetUsd: number;
  monthlyBudgetUsd: number;
  owner: string;
  /** Lifetime (never-resetting) spend cap — set only for free-tier sandbox
   * tenants. See budget.evaluate() on the Python side. */
  sandboxBudgetUsd?: number;
  /** The owner's own words about a fresh project (optional). */
  brief?: { goal?: string; poc_means?: string };
}): Record<string, unknown> {
  const goal = input.brief?.goal?.trim().slice(0, 600) ?? "";
  const pocMeans = input.brief?.poc_means?.trim().slice(0, 600) ?? "";
  return {
    name: input.name,
    description: input.description,
    source: {
      kind: "github",
      repo: input.repoFullName,
      default_branch: input.defaultBranch,
    },
    weekly_budget_usd: input.weeklyBudgetUsd,
    monthly_budget_usd: input.monthlyBudgetUsd,
    owner: input.owner,
    // Only projects onboarded from here on can enter launch mode; existing
    // projects never get this key (openspec always-busy-crew, stage-and-launch).
    launch_eligible: true,
    // Silence is not approval for a new project: no item goes ahead on a timeout.
    initiative: { default_yes_enabled: false },
    ...(goal || pocMeans ? { launch_brief: { goal, poc_means: pocMeans } } : {}),
    ...(input.sandboxBudgetUsd !== undefined
      ? { sandbox_budget_usd: input.sandboxBudgetUsd }
      : {}),
  };
}
