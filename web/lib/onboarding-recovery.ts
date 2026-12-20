import type { sql } from "./db";

type Row = {
  slug: string;
  name: string;
  status: string | null;
  generated: boolean;
  goals: { vision?: string; targets?: string; goals?: string[] } | null;
};

export function setupStatus(status: string | null, generated: boolean, founder = false): string {
  if (generated) return "First analysis recorded";
  if (status === "running") return "First analysis is running";
  if (status === "pending") return "First analysis is queued";
  if (status === "dead" || status === "succeeded") return "First analysis ended without a dossier";
  return founder
    ? "First analysis not queued; contact the platform operator to restart it"
    : "First analysis not yet queued; the scheduler checks eligible new projects after one hour";
}

export async function loadOnboardingRecovery(db: ReturnType<typeof sql>, tenantId: string, founder = false) {
  const rows = (await db`
    SELECT p.project AS slug,
           COALESCE(p.manifest_json->>'name', p.project) AS name,
           j.status,
           EXISTS (
             SELECT 1 FROM dossier_drafts d
             WHERE d.tenant_id = ${tenantId} AND d.project = COALESCE(p.manifest_json->>'name', p.project)
               AND COALESCE(d.payload->>'crew_version', '') <> 'onboarding-qa/v1'
               AND d.status <> 'rejected'
           ) AS generated,
           CASE WHEN o.payload->'projects'->p.project->'goal_recovery'->>'goalsNotSaved' = 'true'
             THEN o.payload->'projects'->p.project->'goal_recovery'->'draft' ELSE NULL END AS goals
    FROM tenant_projects p
    INNER JOIN tenant_onboarding o ON o.tenant_id = p.tenant_id
    LEFT JOIN LATERAL (
      SELECT status FROM jobs
      WHERE tenant_id = ${tenantId} AND project = p.project AND kind = 'dossier_analysis'
      ORDER BY CASE WHEN status IN ('running', 'pending') THEN 0 ELSE 1 END, created_at DESC
      LIMIT 1
    ) j ON TRUE
    WHERE p.tenant_id = ${tenantId}
      AND o.payload->'projects'->p.project ? 'completion'
    ORDER BY name
  `) as Row[];
  return rows.map((row) => ({
    slug: row.slug,
    name: row.name,
    analysis: setupStatus(row.status, row.generated, founder),
    unsavedGoals: row.goals
      ? [row.goals.vision, row.goals.targets, ...(row.goals.goals ?? [])].filter(Boolean).join("\n")
      : null,
  }));
}
